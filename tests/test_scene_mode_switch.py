"""Show bodies as blocks draws again only the bodies shown: a body hidden at the switch lets its
drawing go and keeps its cells, and is drawn the new way the next time it is shown, to the same
pixels, picks and outline as a body shown through the switch; a body hidden before its cells
arrive is drawn only once shown."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_solid_pieces import _pieces_view

SWITCH = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const settled=()=>new Promise(next=>{const wait=()=>{draw();if(three.pending()!==0){setTimeout(wait,20);return;}next();};wait();});
 const context=canvas.getContext('webgl2');
 const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
  let h=0;for(let i=0;i<data.length;i++)h=(h*31+data[i])|0;return h;};
 const outline=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
  let n=0;for(let i=0;i<data.length;i+=4)if(Math.abs(data[i]-__R__)<=3&&Math.abs(data[i+1]-__G__)<=3&&Math.abs(data[i+2]-__B__)<=3)n++;return n;};
 const tick=document.querySelector('#hud input[data-i="1"]'),blocks=document.getElementById('body-blocks');
 const show=async on=>{if(tick.checked!==on)tick.click();await settled();};
 const asBlocks=async on=>{blocks.checked=on;blocks.dispatchEvent(new Event('change'));await settled();};
 const pick=()=>{draw();const p=project(-75,0,0);return three.under(p.x,p.y,key=>key.startsWith('body:'))?.first()?.key??null;};
 try{
  await settled();
  showGround=showFloor=false;camera.orient(0,1.2);camera.frame([0-O[0],0-O[1],(0-O[2])*vexag],320);
  result.opening={state:three.state('body:1'),bodies:three.stats().bodies};
  // A: the hidden shell shown, then the switch: both drawn as blocks at once.
  await show(true);await asBlocks(true);
  result.a={bodies:three.stats().bodies,pixels:pixels(),pick:pick(),triangles:three.stats().triangles};
  inspector.inspect('body:1');result.a.outline=outline();window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
  await asBlocks(false);
  result.surfaces=pixels();
  // B: the shell hidden, the switch, the shell shown again, and shown and opened in one step
  // (as the search box does) once it has been hidden again: drawn as blocks, outlined.
  await show(false);
  await asBlocks(true);
  result.hiddenAtSwitch={bodies:three.stats().bodies,state:three.state('body:1')};
  await show(true);
  result.b={bodies:three.stats().bodies,pixels:pixels(),pick:pick(),triangles:three.stats().triangles};
  await show(false);await asBlocks(false);await asBlocks(true);
  visible[1]=true;tick.checked=true;inspector.inspect('body:1');result.b.outline=outline();
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
  // Back to surfaces with it hidden, toggled several times, then shown: the opening's pixels.
  await show(false);
  for(const on of [false,true,false,true,false])await asBlocks(on);
  await show(true);
  result.again={bodies:three.stats().bodies,pixels:pixels()};
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='switch-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""
from tests.test_scene_three_engine import OUTLINE_RGB  # noqa: E402

for name, value in zip("RGB", OUTLINE_RGB, strict=True):
    SWITCH = SWITCH.replace(f"__{name}__", str(value))


def _view() -> dict:
    scene = _pieces_view()
    scene["bodies"][1]["visible_default"] = False
    return scene


def test_a_switch_draws_the_bodies_shown_and_a_hidden_one_once_it_is_shown(tmp_path) -> None:
    browser = require_browser("Show bodies as blocks drawing the bodies shown")
    page = before_first_draw(render_scene_html(_view()), SWITCH)
    result = browser_result(browser, tmp_path, page, "switch-result", budget_ms=12000, timeout=150)
    assert "error" not in result, result["error"]
    assert result["glError"] == 0, result
    # The hidden shell is not read as the page opens.
    assert result["opening"] == {"state": "idle", "bodies": [1, 0]}, result
    a, b = result["a"], result["b"]
    assert a["bodies"] == [2, 0], result
    # Hidden at the switch: its drawing let go, its cells kept and its state ready.
    assert result["hiddenAtSwitch"] == {"bodies": [1, 1], "state": "ready"}, result
    # Shown again it is drawn as blocks: the same pixels, pick, triangles and outline as a shell
    # shown through the switch.
    assert b["bodies"] == [2, 0], result
    assert b["pixels"] == a["pixels"] and b["triangles"] == a["triangles"], result
    assert a["pick"] == b["pick"] == "body:1", result
    assert b["outline"] == a["outline"] > 100, result
    # After repeated switches with it hidden, it is drawn as a surface again when shown.
    assert result["again"]["bodies"] == [2, 0], result
    assert result["again"]["pixels"] == result["surfaces"], result
