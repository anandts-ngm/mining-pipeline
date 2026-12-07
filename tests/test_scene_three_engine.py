"""The 3-D view drawn by three.js (?engine=three, the first stage of the owner's decision of 4
December 2026): the page's own WebGL stays the default; under three.js the page makes no WebGL
of its own, and three.js reads each layer itself, on a multisampled canvas; it draws the deposit
bodies with the glow the page's own WebGL gives them, see-through shells and the ground at any
opacity as the page's own WebGL composes them, finds what lies under the pointer, opens its
details (a shell's piece where its record measures its pieces) and marks it in two tones while
they are open, follows the small-pieces switch, gives a shell the box of its whole surface and
draws an IP section on the shells' scale and on its own stretch. The light, the ambient
occlusion, the feature outlines, the edge smoothing and isolation's ghosts are tested for both
engines beside the page's own (test_scene_lighting, test_scene_occlusion, test_scene_outlines,
test_scene_isolation), as are the sample markers, trenches, drill logs, core pXRF tracks and the
holes' stretches inside the deposit bodies in their own tests."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.image_kinds import ImageKind
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import ground_image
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
from tests.test_scene_opening import _cube, _licence, _sheet, _terrain
from tests.test_scene_solid_pieces import _pieces_view

#: The mark round the feature whose details are open: its line in Blueprint's blue 4 and its rim
#: in Blueprint's black (the drawing standard's two tones).
OUTLINE_RGB = (0x4C, 0x90, 0xF0)
RIM_RGB = (0x11, 0x14, 0x18)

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
  // Colour bodies by deposit model, under Display, on and off again.
  const tick=document.getElementById('by-model');tick.checked=true;tick.dispatchEvent(new Event('change'));
  result.byModel=read().map(s=>s.centre);tick.checked=false;tick.dispatchEvent(new Event('change'));result.back=read().map(s=>s.centre);
  // How many pixels are drawn in the mark's line and in its rim.
  const count=(data,rgb)=>{let n=0;for(let i=0;i<data.length;i+=4)if(Math.abs(data[i]-rgb[0])<=3&&Math.abs(data[i+1]-rgb[1])<=3&&Math.abs(data[i+2]-rgb[2])<=3)n++;return n;};
  const outlined=()=>{const data=pixels();result.rims.push(count(data,__RIM__));return count(data,[__R__,__G__,__B__]);};
  const c=project(__FIRST__,0,__DEPTH__),box=canvas.getBoundingClientRect(),x=box.left+c.x,y=box.top+c.y;
  result.rims=[];result.before=outlined();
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
CHECKS = CHECKS.replace("__RIM__", str(list(RIM_RGB)))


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
    # Colour bodies by deposit model fills the bodies in their models' colours in both engines
    # alike, and off again their quantities' colours come back.
    by_model = {engine: np.array(result["byModel"]) for engine, result in drawn.items()}
    assert np.abs(by_model["three"] - by_model["webgl"]).max() < 20, by_model
    for engine, result in drawn.items():
        assert np.abs(by_model[engine] - centre[engine])[:3].max() > 30, (engine, by_model)
        assert np.abs(np.array(result["back"]) - centre[engine]).max() <= 2, engine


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
    # No pixel is drawn in the mark's blue line or its dark rim until the body's details open,
    # and none after they close.
    assert result["before"] == 0 and result["closed"] == 0, result
    assert result["open"] > 200, result
    before, opened, closed = result["rims"]
    assert before == 0 and closed == 0 and opened > 100, result
    # The page's own WebGL draws no mark.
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
        # Its edges are smoothed by the canvas's multisampling.
        assert result["drawn"]["samples"] > 1, result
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


BOXES = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={engine:engineName};
 try{draw();result.boxes=meshes.map(m=>m.bounds&&m.bounds.map(v=>Math.round(v)));}
 catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='boxes';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


@pytest.mark.parametrize("engine", ["webgl", "three"])
def test_a_shells_box_is_its_whole_surfaces_under_either_engine(tmp_path, engine) -> None:
    """A magnetic shell drawn as its solid above the depth of investigation keeps the box of its
    whole surface, which reaches 60 m below the solid, under three.js as under the page's own
    WebGL: the details, the legend's list of what is on the screen and a row's zoom read it."""

    from tests.test_scene_below_doi import _below_doi_view

    browser = require_browser("a shell's box under either engine")
    page = before_first_draw(render_scene_html(_below_doi_view(beyond=False)), BOXES)
    path = tmp_path / "boxes.html"
    result = browser_result(
        browser,
        tmp_path,
        page,
        "boxes",
        window="1200,800",
        budget_ms=6000,
        path=path,
        url=path.as_uri() + ("?engine=three" if engine == "three" else ""),
    )
    assert "error" not in result, result
    assert result["engine"] == engine
    assert result["boxes"] == [[-40, -40, -60, 40, 40, 40], [60, -20, -20, 90, 20, 20]], result


SEE_THROUGH = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={engine:engineName};
 const done=()=>{const out=document.createElement('pre');out.id='see-through';out.textContent=JSON.stringify(result);document.body.append(out);};
 const context=engineName==='three'?canvas.getContext('webgl2'):gl;
 const ready=()=>engineName==='three'?!!three&&three.pending()===0:surfaces[surfaceIndex]?.status==='ready';
 const wait=()=>{try{if(!ready()){draw();setTimeout(wait,20);return;}
  showGround=showFloor=false;camera.orient(0,0);camera.frame([0-O[0],0-O[1],(-100-O[2])*vexag],700);
  const read=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   const at=(x,y)=>{const i=4*((canvas.height-1-y)*canvas.width+x);return [data[i],data[i+1],data[i+2]];};
   return Object.fromEntries(Object.entries(__POINTS__).map(([k,[e,n,z]])=>{const p=project(e,n,z),x=Math.round(p.x),y=Math.round(p.y),near=[];
    for(let dy=-2;dy<=2;dy++)for(let dx=-2;dx<=2;dx++)near.push(at(x+dx,y+dy));return [k,[0,1,2].map(c=>near.reduce((s,q)=>s+q[c],0)/near.length)];}));};
  result.solid=read();bodyAlpha=0.5;result.see=read();groundOpacity=0.5;result.both=read();bodyAlpha=1;result.ground=read();
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 done();};
 wait();
},300));
"""
#: Where the see-through test reads the view (east, north, RL): on shell A alone, where shell B
#: lies over A, on B alone, each on the shells' tops, and on the ground beside them.
SEE_POINTS = {
    "a": (-90.0, 0.0, -90.0),
    "overlap": (-15.0, 0.0, -90.0),
    "b": (50.0, 0.0, -90.0),
    "ground": (300.0, 0.0, 0.0),
}
SEE_STAGES = ("solid", "see", "both", "ground")


def _see_through(tmp_path, engine: str, reverse: bool) -> dict:
    browser = require_browser("see-through shells and ground under three.js")
    scene = _licence()
    _terrain(scene)
    rgba = np.zeros((10, 20, 4), np.uint8)
    rgba[...] = (110, 110, 110, 255)
    extent = (-1000, -500, 1000, 500)
    picture = ground_image(rgba, extent, kind=ImageKind.PICTURE)
    scene["surfaces"] = [{"name": "Ground", "extent": list(extent), **picture}]
    base = scene["bodies"][0]
    # Two shells of one quantity at two levels, B overlapping A in plan, both beneath the ground.
    shells = [
        {**base, "name": "A", "level": 12.5, "colour": [0.85, 0.13, 0.13],
         **encode_display_surface(*_cube((-60.0, 0.0, -150.0), 60.0))},
        {**base, "name": "B", "level": 25.0, "colour": [0.13, 0.25, 0.85],
         **encode_display_surface(*_cube((20.0, 0.0, -140.0), 50.0))},
    ]  # fmt: skip
    scene["bodies"] = shells[::-1] if reverse else shells
    points = {key: list(value) for key, value in SEE_POINTS.items()}
    page = before_first_draw(
        render_scene_html(scene), SEE_THROUGH.replace("__POINTS__", str(points))
    )
    path = tmp_path / f"see_{engine}_{int(reverse)}.html"
    url = path.as_uri() + ("?engine=three" if engine == "three" else "")
    result = browser_result(
        browser,
        tmp_path,
        page,
        "see-through",
        window="1200,800",
        budget_ms=8000,
        path=path,
        url=url,
    )
    assert "error" not in result and result["glError"] == 0, result
    assert result["engine"] == engine, result
    return {
        stage: {point: np.array(result[stage][point]) for point in SEE_POINTS}
        for stage in SEE_STAGES
    }


def test_three_draws_see_through_shells_and_ground_as_the_pages_own_webgl_does(tmp_path) -> None:
    """Shells below full opacity are composed without sorting (weighted blended order-independent
    transparency, as the page's own WebGL composes them), so listing them the other way round
    changes no pixel; the ground below full opacity is laid over them and over the backdrop. Each
    stage (solid shells under the opaque ground, see-through shells, then the ground at half
    opacity over them and over solid shells) is drawn as the page's own WebGL draws it, to within
    the two engines' light."""

    drawn = {
        (engine, reverse): _see_through(tmp_path, engine, reverse)
        for engine in ("webgl", "three")
        for reverse in (False, True)
    }
    three, webgl = drawn[("three", False)], drawn[("webgl", False)]
    for stage in SEE_STAGES:
        for point in SEE_POINTS:
            reversed_ = drawn[("three", True)][stage][point]
            assert np.abs(three[stage][point] - reversed_).max() <= 2, (stage, point)
            difference = np.abs(three[stage][point] - webgl[stage][point]).max()
            assert difference <= 16, (stage, point, three[stage], webgl[stage])
    # Seen through, B over A takes some of each colour: redder than B alone, bluer than A alone.
    overlap, a, b = (three["see"][point] for point in ("overlap", "a", "b"))
    assert overlap[0] > b[0] + 10 and overlap[2] > a[2] + 10, three["see"]
    # The ground below full opacity lets the backdrop through beside the shells.
    assert np.abs(three["ground"]["ground"] - three["solid"]["ground"]).max() > 10, three


FACE_ON_THE_GROUND = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={engine:engineName};
 const done=()=>{const out=document.createElement('pre');out.id='face-on-ground';out.textContent=JSON.stringify(result);document.body.append(out);};
 const context=engineName==='three'?canvas.getContext('webgl2'):gl;
 const ready=()=>engineName==='three'?!!three&&three.pending()===0:surfaces[surfaceIndex]?.status==='ready';
 const wait=()=>{try{if(!ready()){draw();setTimeout(wait,20);return;}
  showGround=showFloor=false;layerAlpha[1]=0.5;camera.orient(0,1);camera.frame([-60-O[0],0-O[1],(0-O[2])*vexag],500);
  const read=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   const p=project(-60,0,__TOP__),x=Math.round(p.x),y=Math.round(p.y),near=[];
   for(let dy=-2;dy<=2;dy++)for(let dx=-2;dx<=2;dx++){const i=4*((canvas.height-1-y-dy)*canvas.width+x+dx);near.push([data[i],data[i+1],data[i+2]]);}
   return [0,1,2].map(c=>near.reduce((s,q)=>s+q[c],0)/near.length);};
  result.over=read();groundOpacity=0;result.bare=read();
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 done();};
 wait();
},300));
"""
#: How far the top of the shell in the face-on-the-ground test lies above the flat ground, in
#: metres: within the step its rank sets it behind the ground at that test's slant, and many of
#: the depth buffer's steps there.
FACE_ABOVE_GROUND_M = 0.3


def test_three_lays_the_ground_over_a_shell_face_lying_on_it_as_the_pages_own_webgl_does(
    tmp_path,
) -> None:
    """A shell's face lying on the ground, as an inversion's shell cut at the terrain has, is
    drawn behind the ground by its rank's step, so the ground over the solids is laid over it, as
    the page's own WebGL lays it; while a see-through shell is shown too, three.js composes the
    ground over the solids in its see-through pass, which takes the solids' depth with their
    ranks' steps as the frame draws them. Without the steps the face, a few centimetres above
    the ground, came out in front of it there and showed bare in patches."""

    browser = require_browser("the ground over a shell's face lying on it under three.js")
    scene = _licence()
    _terrain(scene)
    rgba = np.zeros((10, 20, 4), np.uint8)
    rgba[...] = (110, 110, 110, 255)
    extent = (-1000, -500, 1000, 500)
    picture = ground_image(rgba, extent, kind=ImageKind.PICTURE)
    scene["surfaces"] = [{"name": "Ground", "extent": list(extent), **picture}]
    base = scene["bodies"][0]
    top = FACE_ABOVE_GROUND_M
    scene["bodies"] = [
        {**base, "name": "On the ground", "level": 12.5, "colour": [0.85, 0.13, 0.13],
         **encode_display_surface(*_cube((-60.0, 0.0, top - 60.0), 60.0))},
        {**base, "name": "See-through", "level": 25.0, "colour": [0.13, 0.25, 0.85],
         **encode_display_surface(*_cube((400.0, 0.0, -200.0), 40.0))},
    ]  # fmt: skip
    drawn = {}
    for engine in ("webgl", "three"):
        page = before_first_draw(
            render_scene_html(scene), FACE_ON_THE_GROUND.replace("__TOP__", str(top))
        )
        path = tmp_path / f"face_{engine}.html"
        result = browser_result(
            browser,
            tmp_path,
            page,
            "face-on-ground",
            window="1200,800",
            budget_ms=8000,
            path=path,
            url=f"{path.as_uri()}?engine={engine}",
        )
        assert "error" not in result and result["glError"] == 0, result
        assert result["engine"] == engine, result
        drawn[engine] = {key: np.array(result[key]) for key in ("over", "bare")}
    for engine, read in drawn.items():
        assert np.abs(read["over"] - read["bare"]).max() > 20, (engine, read)
    assert np.abs(drawn["three"]["over"] - drawn["webgl"]["over"]).max() <= 16, drawn


SECTIONS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={engine:engineName};
 try{
  const own=engineName!=='three',context=own?gl:canvas.getContext('webgl2');
  const arrived=()=>own?textured.every(m=>!texturedVisible[m.toggle]||!!m.tex):three.pending()===0;
  const settle=async()=>{for(let k=0;k<200;k++){draw();if(arrived())return;await new Promise(r=>setTimeout(r,25));}throw Error('the section did not arrive');};
  S.bodies.forEach((_,i)=>{visible[i]=false;});showGround=showFloor=false;
  camera.orient(0,1.5);camera.frame([400-O[0],100-O[1],(-100-O[2])*vexag],450);
  const read=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   return __POINTS__.map(([e,n,z])=>{const p=project(e,n,z),x=Math.round(p.x),y=canvas.height-1-Math.round(p.y),near=[];
    for(let dy=-1;dy<=1;dy++)for(let dx=-1;dx<=1;dx++){const i=4*((y+dy)*canvas.width+x+dx);near.push([data[i],data[i+1],data[i+2]]);}
    return [0,1,2].map(c=>near.reduce((s,q)=>s+q[c],0)/near.length);});};
  await settle();result.fixed=read();
  setSectionStretch(true);await settle();result.stretched=read();
  setSectionStretch(false);await settle();result.back=read();
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='sections';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""
#: Where the section test reads the view (east, north, RL): two in the section's chargeable upper
#: half, one in its lower half above its depth of investigation and one below it, each at least a
#: cell from where the chargeability changes, so the picture's nearest pixel and its neighbours
#: agree there (SwiftShader filters a picture that is anisotropically filtered between its pixels
#: even when it is magnified, which three.js, asking for no anisotropy with nearest pixels, does
#: not).
SECTION_POINTS = [(260.0, 100.0, -30.0), (360.0, 100.0, -60.0), (460.0, 100.0, -125.0)]
SECTION_POINTS += [(540.0, 100.0, -175.0)]


def _blocky_section() -> list[dict]:
    """The section of test_scene_colour_bars with 40 mV/V above 100 m depth and 3 mV/V below."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.licence_scene import section_layers

    x = np.arange(0.0, 400.0, 20.0)
    z = np.arange(-195.0, 0.0, 10.0)
    ground = np.zeros(len(x))
    field = np.tile(np.where(z > -100.0, 40.0, 3.0)[:, None], (1, len(x)))
    scales = {
        name: color_ramps.resolve_scale(color_ramps.quantity_style(name, unit=unit), values)
        for name, unit, values in (
            ("chargeability", "mV/V", field),
            ("resistivity", "ohm m", field * 100),
        )
    }
    section = SimpleNamespace(
        x=x, z=z, ground=ground, fields={"chargeability": field, "resistivity": field * 100},
        doi={"chargeability": ground - 150.0, "resistivity": ground - 150.0}, scales=scales,
    )  # fmt: skip
    line = SimpleNamespace(
        line_id="L-07", run_id="run-l07",
        stations=pd.DataFrame({"station_m": [0.0, 400.0], "easting": [200.0, 600.0], "northing": [100.0, 100.0]}),
    )  # fmt: skip
    return section_layers(line, section, lambda e, n: np.zeros(np.shape(e)), visible=True)


def _sections(tmp_path, engine: str) -> dict:
    browser = require_browser("an IP section drawn by three.js")
    scene = _licence()
    scene["bounds"].update(zmin=-250)
    scene["textured"] = _blocky_section()
    checks = SECTIONS.replace("__POINTS__", str([list(p) for p in SECTION_POINTS]))
    page = before_first_draw(render_scene_html(scene), checks)
    path = tmp_path / f"sections_{engine}.html"
    url = path.as_uri() + ("?engine=three" if engine == "three" else "")
    result = browser_result(
        browser, tmp_path, page, "sections", window="1200,800", budget_ms=8000, path=path, url=url
    )
    assert "error" not in result and result["glError"] == 0, result
    assert result["engine"] == engine, result
    return {stage: np.array(result[stage]) for stage in ("fixed", "stretched", "back")}


def test_three_draws_an_ip_section_and_its_own_stretch_as_the_pages_own_webgl_does(tmp_path):
    """A section hung below its line is drawn from its picture on the shells' fixed scale, and
    on its own stretch while the reader asks for it, by three.js as by the page's own WebGL, to
    within the two engines' filtering; switched back, it is drawn as it opened."""

    drawn = {engine: _sections(tmp_path, engine) for engine in ("webgl", "three")}
    for stage in ("fixed", "stretched", "back"):
        difference = np.abs(drawn["three"][stage] - drawn["webgl"][stage]).max()
        assert difference <= 12, (stage, drawn["three"][stage], drawn["webgl"][stage])
    for engine, stages in drawn.items():
        # The stretch changes the colours drawn, so the section is drawn and read from its image.
        assert np.abs(stages["stretched"] - stages["fixed"]).max() > 30, (engine, stages)
        assert np.abs(stages["back"] - stages["fixed"]).max() <= 2, (engine, stages)
