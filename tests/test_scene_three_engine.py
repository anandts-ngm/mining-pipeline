"""The 3-D view drawn by three.js: it draws with the one WebGL 2 context it asks for on the
page's canvas, multisampled, and reads each layer itself; it draws the deposit bodies with their
glow, composes see-through shells without sorting and lays the ground at any opacity over them,
finds what lies under the pointer, opens its details (a shell's piece where its record measures
its pieces, drawn as its surface or as its cells) and marks it in two tones while they are open,
draws and picks every piece of a
shell however small, gives a shell the box of all its cells, those beyond its depth of
investigation too, lays the ground over a shell's face lying on it and draws an IP section on its
own stretch and on the shells' scale. The light,
the edge smoothing and isolation's ghosts are tested in test_scene_lighting,
test_scene_antialiasing and test_scene_isolation, as are
the sample markers, trenches, drill logs, core pXRF tracks and the holes' stretches inside the
deposit bodies in their own tests."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.products import color_ramps
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import cell_mask, cell_record
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_colour_bars import section_layers_of
from tests.test_scene_deposit_glow import (
    BODIES,
    DEPTH,
    FIRST,
    RADIUS,
    SPACING,
    _scene,
    saturation,
)
from tests.test_scene_frame_and_ground import _cells
from tests.test_scene_opening import _licence, _terrain
from tests.test_scene_solid_pieces import _pieces_view


def _bytes(colour: str) -> tuple[int, ...]:
    return tuple(int(colour[k : k + 2], 16) for k in (1, 3, 5))


#: The mark round the feature whose details are open: its line and its rim (the drawing
#: standard's two tones).
OUTLINE_RGB = _bytes(color_ramps.SELECTION_ACCENT_COLOUR)
RIM_RGB = _bytes(color_ramps.SELECTION_RIM_COLOUR)

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const done=()=>{const out=document.createElement('pre');out.id='three';out.textContent=JSON.stringify(result);document.body.append(out);};
 const context=canvas.getContext('webgl2');
 const ready=()=>!!three&&three.pending()===0;
 const wait=()=>{try{if(!ready()){draw();setTimeout(wait,20);return;}
  showGround=showFloor=false;camera.orient(0,0);camera.frame([0-O[0],0-O[1],(__DEPTH__-O[2])*vexag],1000);
  // Colour bodies by deposit model opens on; the quantities' fills are read with it off.
  const tick=document.getElementById('by-model');result.byModelOn=tick.checked;tick.checked=false;tick.dispatchEvent(new Event('change'));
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
  tick.checked=true;tick.dispatchEvent(new Event('change'));
  result.byModel=read().map(s=>s.centre);tick.checked=false;tick.dispatchEvent(new Event('change'));result.back=read().map(s=>s.centre);
  // How many pixels are drawn in the mark's line and in its rim.
  const count=(data,rgb)=>{let n=0;for(let i=0;i<data.length;i+=4)if(Math.abs(data[i]-rgb[0])<=3&&Math.abs(data[i+1]-rgb[1])<=3&&Math.abs(data[i+2]-rgb[2])<=3)n++;return n;};
  const outlined=()=>{const data=pixels();result.rims.push(count(data,__RIM__));return count(data,[__R__,__G__,__B__]);};
  const c=project(__FIRST__,0,__DEPTH__),box=canvas.getBoundingClientRect(),x=box.left+c.x,y=box.top+c.y;
  result.rims=[];result.before=outlined();
  const hit=three.under(x,y)?.first()??null,body=three.under(x,y,key=>key.startsWith('body:'))?.first()??null;
  result.pick={hit:hit&&hit.key,body:body&&body.key,east:body&&body.point[0]+O[0],north:body&&body.point[1]+O[1],rl:body&&body.point[2]+O[2]};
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


@pytest.fixture(scope="module")
def drawn(tmp_path_factory) -> dict:
    """The page drawn as it opens."""

    tmp_path = tmp_path_factory.mktemp("three")
    browser = require_browser("the 3-D view drawn by three.js")
    page = before_first_draw(render_scene_html(_scene()), CHECKS)
    result = browser_result(browser, tmp_path, page, "three", window="1400,800", budget_ms=8000)
    assert "error" not in result, result
    assert result["glError"] == 0, result
    return result


def test_three_draws_the_deposit_bodies_and_their_glow(drawn) -> None:
    ring = np.array(drawn["ring"])
    very_strong, strong, positive, weak, barren_glowing, barren_matte, gold = ring.sum(axis=1)
    assert very_strong > strong > positive > 30, ring
    assert abs(weak) <= 6 and abs(barren_matte) <= 6, ring
    for halo in ring[[0, 1, 2, 4, 6]]:
        assert halo.min() > 0.8 * halo.max(), ring
    assert gold > 0.8 * very_strong, ring
    assert len(ring) == len(BODIES)
    centre = np.array(drawn["centre"])
    whiter = saturation(centre) - saturation(np.array(drawn["rim"]))
    assert whiter[0] > whiter[1] > whiter[2] > 0.05, whiter
    # Colour bodies by deposit model, on when the page opens, fills the bodies in their models'
    # colours, and off their quantities' colours come back.
    assert drawn["byModelOn"], drawn
    by_model = np.array(drawn["byModel"])
    assert np.abs(by_model - centre)[:3].max() > 30, by_model
    assert np.abs(np.array(drawn["back"]) - centre).max() <= 2, drawn["back"]


def test_three_picks_the_feature_under_the_pointer_and_outlines_it_while_its_details_are_open(
    drawn,
) -> None:
    result = drawn
    # The ground lies over the bodies; the details look through it to the body beneath.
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


#: Ahead of a test's checks: draws until every layer shown has been read.
SETTLED = r"""
const settled=()=>new Promise(next=>{const wait=()=>{draw();if(three.pending()!==0){setTimeout(wait,20);return;}next();};wait();});
"""

PIECES = (
    SETTLED
    + r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try{
  await settled();
  showGround=showFloor=false;camera.orient(0,1.2);camera.frame([20-O[0],0-O[1],(-10-O[2])*vexag],200);
  const panel=document.getElementById('feature-inspector'),context=canvas.getContext('webgl2');
  const outlined=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   let n=0;for(let i=0;i<data.length;i+=4)if(Math.abs(data[i]-__R__)<=3&&Math.abs(data[i+1]-__G__)<=3&&Math.abs(data[i+2]-__B__)<=3)n++;return n;};
  const click=(e,n,z)=>{draw();const p=project(e,n,z);canvas.dispatchEvent(new MouseEvent('click',{clientX:Math.round(p.x),clientY:Math.round(p.y),bubbles:true}));
   return {key:panel.hidden?null:panel.dataset.feature,title:panel.querySelector('h2')?.textContent,outline:outlined()};};
  result.big=click(0,-40,-10);result.small=click(75,-20,0);
  inspector.inspect('body:0');result.whole=outlined();
  // Show bodies as blocks draws the shell as its cells: other triangles, the same pieces outlined.
  const triangles=()=>{draw();return three.stats().triangles;},surfaces=triangles(),blocks=document.getElementById('body-blocks');
  blocks.checked=true;blocks.dispatchEvent(new Event('change'));await settled();
  result.blocks={big:click(0,-40,-10),small:click(75,-20,0),changed:triangles()!==surfaces};
  inspector.inspect('body:0');result.blocks.whole=outlined();
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='pieces-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""
)
for name, value in zip("RGB", OUTLINE_RGB, strict=True):
    PIECES = PIECES.replace(f"__{name}__", str(value))


def test_three_opens_and_outlines_the_piece_of_a_shell_under_the_pointer(tmp_path) -> None:
    browser = require_browser("a shell's pieces drawn by three.js")
    page = before_first_draw(render_scene_html(_pieces_view()), PIECES)
    result = browser_result(browser, tmp_path, page, "pieces-result", budget_ms=6000, timeout=120)
    assert "error" not in result, result["error"]
    assert result["glError"] == 0, result
    big, small = result["big"], result["small"]
    # The pieces test_scene_solid_pieces opens.
    assert big["key"] == "piece:0:0" and small["key"] == "piece:0:1", result
    assert big["title"].endswith("· Piece 1 of 2") and small["title"].endswith("· Piece 2 of 2")
    # Each piece is outlined alone, the smaller block's outline the shorter, and the whole
    # shell's goes round both: on the shell's surface as the page opens, and on its cells as
    # blocks.
    assert 0 < small["outline"] < big["outline"] < result["whole"], result
    blocks = result["blocks"]
    assert blocks["changed"], result
    assert blocks["big"]["key"] == "piece:0:0" and blocks["small"]["key"] == "piece:0:1"
    assert 0 < blocks["small"]["outline"] < blocks["big"]["outline"] < blocks["whole"], result


PICK_STRUCTURES = (
    SETTLED
    + r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(next=>setTimeout(next,ms));
 const built=async()=>{for(let k=0;k<200;k++){const [done,shown]=three.stats().bounds;if(done===shown)break;await sleep(25);}return three.stats().bounds;};
 // The shell's top under the pointer, straight down on its middle, by a pick of the shell alone.
 const top=()=>{draw();const p=project(0,0,40),hit=three.under(p.x,p.y,key=>key==='body:0')?.first();return hit&&Math.round(10*(hit.point[2]+O[2]))/10;};
 try{
  await settled();
  showGround=showFloor=false;camera.orient(0,0);camera.frame([0-O[0],0-O[1],(0-O[2])*vexag],400);draw();
  // Opened and at rest: every surface shown has its structure before anything is picked.
  result.opened=await built();
  result.surfaceTop=top();
  // Drawn as blocks while the camera turns: nothing is built until it rests, and then all of it.
  const yaw=camera.yaw,turning=[];camera.orient(yaw+0.002,camera.pitch);draw();
  const blocks=document.getElementById('body-blocks');blocks.checked=true;blocks.dispatchEvent(new Event('change'));draw();
  result.switched=three.stats().bounds;
  for(let k=2;k<=20;k++){camera.orient(yaw+0.002*k,camera.pitch);draw();await sleep(16);turning.push(three.stats().bounds[0]);}
  result.turning=turning;
  camera.orient(yaw,camera.pitch);draw();
  result.rested=await built();
  result.blockTop=top();
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='pick-structures';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""
)


def test_three_builds_the_pick_structures_in_idle_time_and_never_while_the_camera_moves(
    tmp_path,
) -> None:
    """Each surface shown has the bounding volume hierarchy a pick reads built in the browser's
    idle time once the view has opened and rests, so the reader's first pointer move does not
    wait for it (it froze Nergui Undur's view for up to a second, 10 December 2026); none is
    built while the camera turns, after the bodies are drawn again as blocks, until it rests;
    and a pick then finds what is drawn."""

    browser = require_browser("the pick structures built in idle time")
    page = before_first_draw(render_scene_html(_pieces_view()), PICK_STRUCTURES)
    result = browser_result(browser, tmp_path, page, "pick-structures", budget_ms=8000, timeout=120)
    assert "error" not in result, result["error"]
    assert result["glError"] == 0, result
    done, shown = result["opened"]
    assert shown >= 2 and done == shown, result
    assert result["switched"][0] < result["switched"][1], result
    assert set(result["turning"]) == {result["switched"][0]}, result
    assert result["rested"][0] == result["rested"][1] == result["switched"][1], result
    # A pick through the structures built in idle time finds the shell's top at the ground,
    # 40 m, drawn either way.
    assert result["surfaceTop"] == result["blockTop"] == 40.0, result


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
 const result={};
 const done=()=>{const out=document.createElement('pre');out.id='contexts';out.textContent=JSON.stringify(result);document.body.append(out);};
 const wait=()=>{try{if(!(three&&three.pending()===0)){draw();setTimeout(wait,20);return;}
  draw();Object.assign(result,window.__webgl,{drawn:three.stats()});
 }catch(e){result.error=String(e&&e.stack||e);}
 done();};
 wait();
},300));
"""


def test_three_draws_with_the_one_webgl2_context_on_a_multisampled_canvas(tmp_path) -> None:
    """three.js draws with the one WebGL 2 context it asks for on the page's canvas; nothing on
    the page makes a WebGL 1 context or object beside it, so no layer is read twice."""

    browser = require_browser("the page's one WebGL 2 context")
    page = before_first_draw(render_scene_html(_scene()), CONTEXTS)
    assert page.count("<head>") == 1
    page = page.replace("<head>", "<head>" + WEBGL_RECORDER)
    result = browser_result(browser, tmp_path, page, "contexts", window="1400,800", budget_ms=8000)
    assert "error" not in result, result
    assert result["contexts"] == ["webgl2#c"], result
    assert result["made"] == 0, result
    assert result["drawn"]["geometries"] > 0 and result["drawn"]["triangles"] > 0, result
    # Its edges are smoothed by the canvas's multisampling.
    assert result["drawn"]["samples"] > 1, result


EVERY_PIECE = (
    SETTLED
    + r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const done=()=>{const out=document.createElement('pre');out.id='pieces';out.textContent=JSON.stringify(result);document.body.append(out);};
 try{
  await settled();
  const context=canvas.getContext('webgl2');
  const frame=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);return data;};
  // The pixels within 5 of the small block's middle that the shell changes.
  const p=project(300,0,-30),x0=Math.round(p.x),y0=canvas.height-1-Math.round(p.y);
  const differ=(a,b)=>{let n=0;for(let dy=-5;dy<=5;dy++)for(let dx=-5;dx<=5;dx++){const i=4*((y0+dy)*canvas.width+x0+dx);if(Math.abs(a[i]-b[i])+Math.abs(a[i+1]-b[i+1])+Math.abs(a[i+2]-b[i+2])>6)n++;}return n;};
  const shown=frame();result.picked=three.under(p.x,p.y,key=>key==='body:0')?.first()?.key??null;
  result.inspected=inspector.pick(p.x,p.y)?.key??null;
  visible[0]=false;const hidden=frame();visible[0]=true;
  result.changed=differ(shown,hidden);result.switch=!!document.getElementById('pieces');
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 done();
},300));
"""
)


def test_three_draws_and_picks_every_piece_of_a_shell(tmp_path) -> None:
    """A shell of four pieces on a 25 m model: blocks of 100 m and of one cell, and slabs one
    cell thick of 100 m and 50 m square. The one-cell block, under the eight cells a switch once
    left out (removed on the owner's request of 9 December 2026), is drawn and picked like the
    rest, and no switch offers to hide it."""

    browser = require_browser("every piece of a shell under three.js")
    scene = _licence()
    centres = [
        _block((-300.0, 0.0, -40.0), 50.0),
        _block((300.0, 0.0, -30.0), 12.5),
        _block((0.0, 300.0, -20.0), 50.0, thick=25.0),
        _block((0.0, -300.0, -20.0), 25.0, thick=25.0),
    ]
    for key in ("vertices", "faces"):
        scene["bodies"][0].pop(key, None)
    scene["bodies"][0]["cell_mask"] = cell_record(np.vstack(centres), 25.0)
    scene["bodies"][0]["display_cell_m"] = 25.0
    page = before_first_draw(render_scene_html(scene), EVERY_PIECE)
    result = browser_result(browser, tmp_path, page, "pieces", window="1200,800", budget_ms=6000)
    assert "error" not in result, result
    assert result["glError"] == 0, result
    assert result["picked"] == result["inspected"] == "body:0", result
    assert result["changed"] > 20 and result["switch"] is False, result


BOXES = (
    SETTLED
    + r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try{await settled();result.boxes=meshes.map(m=>m.bounds&&m.bounds.map(v=>Math.round(v)));}
 catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='boxes';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""
)


def test_a_shells_box_holds_all_its_cells(tmp_path) -> None:
    """A shell's box holds all its cells, those beyond its depth of investigation, drawn faint,
    as well as those inside: the details, the legend's list of what is on the screen and a row's
    zoom read it. The first shell's cells below RL -20 are beyond it."""

    browser = require_browser("a shell's box")
    scene = _licence()
    base = {
        key: value for key, value in scene["bodies"][0].items() if key not in ("vertices", "faces")
    }
    held = np.ones((10, 8, 8), bool)
    beyond = np.zeros_like(held)
    beyond[:4] = True
    scene["bodies"] = [
        {**base, "name": "Half beyond", "cell_mask": cell_mask(held, (-40.0, -40.0, -60.0), 10.0, beyond=beyond)},
        {**base, "name": "Inside", "level": 25.0, "cell_mask": _cells((75.0, 0.0, 0.0), 15.0, 10.0)},
    ]  # fmt: skip
    page = before_first_draw(render_scene_html(scene), BOXES)
    result = browser_result(browser, tmp_path, page, "boxes", window="1200,800", budget_ms=6000)
    assert "error" not in result, result
    assert result["boxes"] == [[-40, -40, -60, 40, 40, 40], [60, -15, -15, 90, 15, 15]], result


SEE_THROUGH = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const done=()=>{const out=document.createElement('pre');out.id='see-through';out.textContent=JSON.stringify(result);document.body.append(out);};
 const context=canvas.getContext('webgl2');
 const ready=()=>!!three&&three.pending()===0;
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


def _see_through(tmp_path, reverse: bool) -> dict:
    browser = require_browser("see-through shells and ground under three.js")
    scene = _licence()
    _terrain(scene)
    base = {
        key: value for key, value in scene["bodies"][0].items() if key not in ("vertices", "faces")
    }
    # Two shells of one quantity at two levels, B overlapping A in plan, both beneath the ground.
    shells = [
        {**base, "name": "A", "level": 12.5, "colour": [0.85, 0.13, 0.13],
         "cell_mask": _cells((-60.0, 0.0, -150.0), 60.0, 10.0)},
        {**base, "name": "B", "level": 25.0, "colour": [0.13, 0.25, 0.85],
         "cell_mask": _cells((20.0, 0.0, -140.0), 50.0, 10.0)},
    ]  # fmt: skip
    scene["bodies"] = shells[::-1] if reverse else shells
    points = {key: list(value) for key, value in SEE_POINTS.items()}
    page = before_first_draw(
        render_scene_html(scene), SEE_THROUGH.replace("__POINTS__", str(points))
    )
    path = tmp_path / f"see_{int(reverse)}.html"
    result = browser_result(
        browser, tmp_path, page, "see-through", window="1200,800", budget_ms=8000, path=path
    )
    assert "error" not in result and result["glError"] == 0, result
    return {
        stage: {point: np.array(result[stage][point]) for point in SEE_POINTS}
        for stage in SEE_STAGES
    }


def test_three_composes_see_through_shells_and_lays_the_ground_over_them(tmp_path) -> None:
    """Shells below full opacity are composed without sorting (weighted blended order-independent
    transparency), so listing them the other way round changes no pixel; the ground below full
    opacity is laid over them and over the backdrop. Each stage is read: solid shells under the
    opaque ground, see-through shells, then the ground at half opacity over them and over solid
    shells."""

    drawn = {reverse: _see_through(tmp_path, reverse) for reverse in (False, True)}
    three = drawn[False]
    for stage in SEE_STAGES:
        for point in SEE_POINTS:
            assert np.abs(three[stage][point] - drawn[True][stage][point]).max() <= 2, (
                stage,
                point,
            )
    # Seen through, B over A takes some of each colour: redder than B alone, bluer than A alone.
    overlap, a, b = (three["see"][point] for point in ("overlap", "a", "b"))
    assert overlap[0] > b[0] + 10 and overlap[2] > a[2] + 10, three["see"]
    # The ground below full opacity lets the backdrop through beside the shells.
    assert np.abs(three["ground"]["ground"] - three["solid"]["ground"]).max() > 10, three


FACE_ON_THE_GROUND = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const done=()=>{const out=document.createElement('pre');out.id='face-on-ground';out.textContent=JSON.stringify(result);document.body.append(out);};
 const context=canvas.getContext('webgl2');
 const ready=()=>!!three&&three.pending()===0;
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


def test_three_lays_the_ground_over_a_shell_face_lying_on_it(tmp_path) -> None:
    """A shell's face lying on the ground, as an inversion's shell cut at the terrain has, is
    drawn behind the ground by its rank's step, so the ground over the solids is laid over it;
    while a see-through shell is shown too, three.js composes the ground over the solids in its
    see-through pass, which takes the solids' depth with their ranks' steps as the frame draws
    them. Without the steps the face, a few centimetres above the ground, came out in front of it
    there and showed bare in patches."""

    browser = require_browser("the ground over a shell's face lying on it under three.js")
    scene = _licence()
    _terrain(scene)
    base = {
        key: value for key, value in scene["bodies"][0].items() if key not in ("vertices", "faces")
    }
    top = FACE_ABOVE_GROUND_M
    scene["bodies"] = [
        {**base, "name": "On the ground", "level": 12.5, "colour": [0.85, 0.13, 0.13],
         "cell_mask": _cells((-60.0, 0.0, top - 60.0), 60.0, 10.0)},
        {**base, "name": "See-through", "level": 25.0, "colour": [0.13, 0.25, 0.85],
         "cell_mask": _cells((400.0, 0.0, -200.0), 40.0, 10.0)},
    ]  # fmt: skip
    page = before_first_draw(
        render_scene_html(scene), FACE_ON_THE_GROUND.replace("__TOP__", str(top))
    )
    result = browser_result(
        browser, tmp_path, page, "face-on-ground", window="1200,800", budget_ms=8000
    )
    assert "error" not in result and result["glError"] == 0, result
    over, bare = np.array(result["over"]), np.array(result["bare"])
    # The ground is laid over the face: taken away, the face shows bare.
    assert np.abs(over - bare).max() > 20, (over, bare)


SECTIONS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try{
  const context=canvas.getContext('webgl2');
  const arrived=()=>three.pending()===0;
  const settle=async()=>{for(let k=0;k<200;k++){draw();if(arrived())return;await new Promise(r=>setTimeout(r,25));}throw Error('the section did not arrive');};
  S.bodies.forEach((_,i)=>{visible[i]=false;});showGround=showFloor=false;
  camera.orient(0,1.5);camera.frame([400-O[0],100-O[1],(-100-O[2])*vexag],450);
  const read=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   return __POINTS__.map(([e,n,z])=>{const p=project(e,n,z),x=Math.round(p.x),y=canvas.height-1-Math.round(p.y),near=[];
    for(let dy=-1;dy<=1;dy++)for(let dx=-1;dx<=1;dx++){const i=4*((y+dy)*canvas.width+x+dx);near.push([data[i],data[i+1],data[i+2]]);}
    return [0,1,2].map(c=>near.reduce((s,q)=>s+q[c],0)/near.length);});};
  await settle();result.opening=read();
  setSectionStretch(false);await settle();result.fixed=read();
  setSectionStretch(true);await settle();result.stretched=read();
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='sections';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""
#: Where the section test reads the view (east, north, RL): two in the section's chargeable upper
#: half, one in its lower half above its depth of investigation and one below it, each at least a
#: cell from where the chargeability changes and at least 15 m from the section's lines (its
#: depth of investigation at 140 m and its contour at 12.5 mV/V), so the picture there is one
#: value's colour, the section being drawn between its cell centres as the IP package draws it.
SECTION_POINTS = [(260.0, 100.0, -30.0), (360.0, 100.0, -60.0), (460.0, 100.0, -125.0)]
SECTION_POINTS += [(540.0, 100.0, -175.0)]


def _blocky_section() -> list[dict]:
    """The section of test_scene_colour_bars with 40 mV/V above 100 m depth and 3 mV/V below."""

    return section_layers_of(lambda elevation: np.where(elevation > -100.0, 40.0, 3.0))


def _block(centre, half: float, thick: float | None = None) -> np.ndarray:
    """The centres of the 25 m cells of a block 2 x ``half`` square about ``centre`` and as
    thick (or ``thick`` metres)."""

    steps = np.arange(-half + 12.5, half, 25.0)
    depth = steps if thick is None else np.arange(-thick / 2 + 12.5, thick / 2, 25.0)
    east, north, up = np.meshgrid(steps, steps, depth)
    return np.column_stack((east.ravel(), north.ravel(), up.ravel())) + centre


def test_three_draws_an_ip_section_on_its_own_stretch_and_on_the_shells_scale(tmp_path):
    """A section hung below its line opens drawn from its picture on its own stretch, as the IP
    packages draw it, and on the shells' fixed scale while the reader asks for it; switched back,
    it is drawn as it opened."""

    browser = require_browser("an IP section drawn by three.js")
    scene = _licence()
    scene["bounds"].update(zmin=-250)
    scene["textured"] = _blocky_section()
    checks = SECTIONS.replace("__POINTS__", str([list(p) for p in SECTION_POINTS]))
    page = before_first_draw(render_scene_html(scene), checks)
    result = browser_result(browser, tmp_path, page, "sections", window="1200,800", budget_ms=8000)
    assert "error" not in result and result["glError"] == 0, result
    opening, fixed, stretched = (
        np.array(result[stage]) for stage in ("opening", "fixed", "stretched")
    )
    # The chargeable upper half is drawn in one colour, unlike the half below it.
    assert np.abs(fixed[0] - fixed[1]).max() <= 6, fixed
    assert np.abs(fixed[0] - fixed[2]).max() > 30, fixed
    # The stretch changes the colours drawn, so the section is drawn and read from its image.
    assert np.abs(stretched - fixed).max() > 30, (fixed, stretched)
    assert np.abs(opening - stretched).max() <= 2, (opening, stretched)
