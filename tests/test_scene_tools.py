"""The view's tools: shells drawn as their cells, solid inside their depth of investigation and
faint beyond it, view presets, going to an area, the slice, the measuring tape, the language
toggle and the snapshot."""

import numpy as np

from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import cell_mask
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene


def _halved_shell(body: dict) -> None:
    """The base scene's shell as the 5 m cells of its 200 m square, their tops at its height:
    those south-east of its diagonal inside the depth of investigation, the rest beyond it."""

    for key in ("vertices", "faces"):
        body.pop(key, None)
    i, j = np.meshgrid(np.arange(40), np.arange(40), indexing="xy")
    held = np.ones((1, 40, 40), bool)
    beyond = (i < j)[None]
    body["cell_mask"] = cell_mask(held, (-100.0, -100.0, -5.0), 5.0, beyond=beyond)


def test_the_view_tools_measure_slice_and_speak_mongolian(tmp_path):
    browser = require_browser("the view's slice, measure, presets and language toggle")
    scene = _scene()
    body = scene["bodies"][0]
    _halved_shell(body)
    body.update(
        inside_doi_fraction=0.5,
        inside_doi_basis="sensitivity_doi_ip_index at most 0.4",
        scope_area="Zuun",
        scope_method="3-D IP",
        level_kind="absolute",
    )
    scene["focus_areas"] = [
        {"name": "Inspection test", "bounds": [-100, -100, 100, 100], "elevation_m": 0},
        {"name": "Zuun", "bounds": [-50, -50, 50, 50], "elevation_m": 0},
    ]
    scene["translations"] = {"mn": {"Zuun": "Зүүн", "Inspection test": "Шалгалт"}}
    page = render_scene_html(scene)
    # The checks start once three.js has read the surfaces, which waits for meshoptimizer's decoder
    # (scene_page.decoderReady), and the shell's cells.
    checks = r"""
decoderReady.then(() => new Promise(next => {const wait=()=>{draw();if(three.pending()!==0){setTimeout(wait,20);return;}next();};wait();})).then(() => {
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 const near=(a,b,tolerance)=>Math.abs(a-b)<=tolerance;
 try{
  SceneI18n.set('en');
  const row=document.querySelector('input[data-i="0"]').closest('label');
  check(row.textContent.includes('Chargeability ≥ 12.5 mV/V (chargeable threshold)'),'shell named from its quantity and level: '+row.textContent);
  check(row.textContent.includes('50% within the depth of investigation'),'shell names its share inside the DOI');
  // The shell is listed under its area and its level, named by its survey.
  const level=row.closest('details.level-group'),area=level&&level.parentElement.closest('details.area-group');
  check(area&&area.querySelector(':scope>summary').textContent==='Zuun'&&level.querySelector(':scope>summary').textContent==='Chargeability (chargeable threshold)','shells listed by area and level');
  check(row.textContent.startsWith('3-D IP'),'a shell under its level named by its survey: '+row.textContent);
  // A judged shell is drawn as all its cells, those beyond the DOI faint, and no switch
  // draws more or less of it.
  check(!document.getElementById('beyond'),'a switch draws shells beyond the depth of investigation');
  const struck=(e,n)=>{draw();const p=project(e,n,0);return threePick(p.x,p.y,key=>key==='body:0')?.key??null;};
  check(struck(50,-50)==='body:0'&&struck(-50,50)==='body:0','every cell of the shell is drawn');
  document.querySelector('[data-view="plan"]').click();
  {const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);canvas.getContext('webgl2').readPixels(0,0,canvas.width,canvas.height,WebGL2RenderingContext.RGBA,WebGL2RenderingContext.UNSIGNED_BYTE,data);return data;};
   const rgb=(data,e,n)=>{const p=project(e,n,0),i=4*((canvas.height-1-Math.round(p.y))*canvas.width+Math.round(p.x));return [data[i],data[i+1],data[i+2]];};
   const shown=pixels();visible[0]=false;const bare=pixels();visible[0]=true;draw();
   const change=(e,n)=>rgb(shown,e,n).reduce((s,v,c)=>s+Math.abs(v-rgb(bare,e,n)[c]),0);
   result.change=[change(50,-50),change(-50,50)];
   check(result.change[1]>10&&result.change[1]<0.6*result.change[0],'the cells beyond the DOI are drawn faint: '+result.change);}
  check(camera.yaw===0&&camera.pitch===0,'plan view looks straight down, north up');
  check(near(compassAngle,0,0.01),'the north arrow points up in plan');
  check(/m · scale at the view centre/.test(document.getElementById('scale-text').textContent),'scale bar labelled');
  check(document.getElementById('coords').textContent.includes('EPSG:32649')&&document.getElementById('coords').textContent.includes('VE ×1.0'),'status bar names the coordinate system and exaggeration');
  const inside=project(50,-50,0),outside=project(-50,50,0);
  check(inspector.pick(inside.x,inside.y)?.key==='body:0','the solid part of a shell is picked');
  check(inspector.pick(outside.x,outside.y)?.key==='body:0','the faint part beyond the DOI opens the same shell');
  const drawn=pointAt(inside.x,inside.y),at=drawn&&drawn.map((v,k)=>v+O[k]);
  check(at&&near(at[0],50,2)&&near(at[1],-50,2)&&near(at[2],0,2),'the depth pick finds the drawn point: '+JSON.stringify(at));
  // Measuring: two clicks on the shell; the inspector stays closed while measuring.
  document.getElementById('tool-measure').click();
  const click=q=>{canvas.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,clientX:q.x,clientY:q.y}));canvas.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:q.x,clientY:q.y}));};
  click(project(50,-50,0));click(project(80,-60,0));
  check(measurePoints.length===2,'two points measured');
  const r=SceneTools.measure(measurePoints[0],measurePoints[1]);
  check(near(r.slope,Math.hypot(30,10),1)&&near(r.azimuth,108.43,2)&&near(r.vertical,0,1),'distance and bearing: '+JSON.stringify(r));
  check(document.getElementById('measure-result').textContent.includes('Slope distance'),'the measurement is read out');
  check(document.getElementById('feature-inspector').hidden,'measuring clicks do not open the details');
  document.getElementById('tool-measure').click();check(!measurePoints.length&&document.getElementById('measure-panel').hidden,'closing the tape clears it');
  // Slicing: a horizontal cut below the shell removes it from view and from picking.
  document.getElementById('tool-slice').click();
  const mode=document.getElementById('slice-mode');mode.value='horizontal';mode.dispatchEvent(new Event('change'));
  const z=document.getElementById('slice-z');z.value='-10';z.dispatchEvent(new Event('input'));
  check(clip.mode===2&&near(clip.z,-10,0.01),'horizontal cut set');draw();
  check(inspector.pick(inside.x,inside.y)?.key!=='body:0'&&threePick(inside.x,inside.y)?.key!=='body:0','a cut-away shell is neither picked nor measured');
  // A north-south slab 20 m thick through the view centre keeps only the ground near x = 0.
  mode.value='vertical';mode.dispatchEvent(new Event('change'));
  const width=document.getElementById('slice-width');width.value='20';width.dispatchEvent(new Event('input'));
  document.getElementById('slice-centre').click();draw();
  check(clip.mode===1&&near(clip.w,20,0.01),'vertical slab set');
  const kept=project(5,-50,0);
  check(inspector.pick(kept.x,kept.y)?.key==='body:0'&&inspector.pick(inside.x,inside.y)?.key!=='body:0','the slab keeps only what lies inside it');
  document.getElementById('slice-face').click();check(near(camera.pitch,1.5707,0.001)&&near(camera.yaw,Math.PI/2,0.001),'facing the section looks along its normal');
  document.getElementById('tool-slice').click();check(clip.mode===0,'closing the slice restores the whole view');
  // Going to an area frames it: the view turns about its middle and the area fills four
  // fifths of the screen beside the panels across or up.
  const go=document.getElementById('goto');go.value='1';go.dispatchEvent(new Event('change'));draw();
  const rect=openArea(),corners=[[-50,-50],[50,-50],[50,50],[-50,50]].map(([e,n])=>{const p=mulVec(currentMvp,[e-O[0],n-O[1],(GZ(e,n)-O[2])*vexag,1]);return [p[0]/p[3],p[1]/p[3]];});
  const across=(Math.max(...corners.map(c=>c[0]))-Math.min(...corners.map(c=>c[0])))/(rect[2]-rect[0]),up=(Math.max(...corners.map(c=>c[1]))-Math.min(...corners.map(c=>c[1])))/(rect[3]-rect[1]);
  check(near(camera.target[0],0,0.01)&&near(camera.target[1],0,0.01)&&near(Math.max(across,up),0.8,0.01),'going to an area frames it: '+[camera.target,across,up]);
  // The legend follows what is shown.
  check(document.getElementById('legend-layers').textContent.includes('Chargeability'),'a shown shell is in the legend');
  const shell=document.querySelector('input[data-i="0"]');shell.checked=false;shell.dispatchEvent(new Event('change'));
  check(!document.getElementById('legend-layers').textContent.includes('Chargeability'),'a hidden shell leaves the legend');
  // Mongolian: the page's words and the project's names change; the data's do not.
  document.querySelector('[data-language="mn"]').click();
  check(document.getElementById('layers-geophysics').querySelector('summary').textContent==='Геофизик','layer groups in Mongolian');
  const listed=document.querySelector('input[data-i="0"]').closest('label'),place=listed.closest('details.area-group').querySelector(':scope>summary').textContent;
  check(place==='Зүүн'&&listed.textContent.startsWith('3D ӨТ'),'area and survey in Mongolian: '+place+' / '+listed.textContent);
  check(document.getElementById('toolbar-title').textContent==='Шалгалт'&&[...go.options].some(o=>o.textContent==='Зүүн'),'project names from the scene translations');
  check(document.querySelector('input[data-i="0"]').closest('label').textContent.includes('Цэнэглэгдэх чадвар ≥ 12.5 mV/V'),'shell names in Mongolian keep their numbers and units');
  check(!document.querySelector('input[data-i="0"]').checked,'state survives the language change');
  document.querySelector('[data-language="en"]').click();
  check(document.getElementById('layers-geophysics').querySelector('summary').textContent==='Geophysics','and back to English');
  check(JSON.stringify(Object.keys(S)).length>0&&canvas.getContext('webgl2').getError()===0,'no WebGL error');
  // The snapshot saves the view with its title band as a PNG, the file made in the page.
  HTMLAnchorElement.prototype.click=function(){result.snapshot=[this.download,this.href.slice(0,5)];finish();};
  document.getElementById('tool-snapshot').click();
 }catch(error){result.error=String(error);finish();}
 function finish(){if(document.getElementById('tools-result'))return;if(!result.error&&result.snapshot)result.passed=true;const output=document.createElement('pre');output.id='tools-result';output.textContent=JSON.stringify(result);document.body.append(output);}
});
"""
    anchor = FIRST_DRAW
    assert page.count(anchor) == 1
    path = tmp_path / "tools.html"
    path.write_text(page.replace(anchor, anchor + checks), encoding="utf8")
    result = browser_result(
        browser,
        tmp_path,
        path.read_text(encoding="utf8"),
        "tools-result",
        path=path,
        window="1200,900",
        budget_ms=5000,
        timeout=60,
    )
    assert result.get("passed"), result
    name, data = result["snapshot"]
    assert name.startswith("Inspection_test_3D_View_") and name.endswith(".png")
    assert data == "blob:"


#: Run in the page before its first draw: the pointer moved across the shell's solid in steps
#: 20 ms apart, with no pause; the status bar's text noted after each step and once it rests.
CURSOR = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={readings:[]};
 const done=()=>{const out=document.createElement('pre');out.id='cursor-result';out.textContent=JSON.stringify(result);document.body.append(out);};
 const wait=()=>{draw();if(three.pending()!==0){setTimeout(wait,20);return;}move();};
 const move=()=>{try{
  let step=0;
  const timer=setInterval(()=>{
   const q=project(-40+6*step,-60,0);
   canvas.dispatchEvent(new PointerEvent('pointermove',{clientX:q.x,clientY:q.y,bubbles:true}));
   result.readings.push(document.querySelector('#coords .here')?.textContent||'');
   if(++step>=20){clearInterval(timer);setTimeout(()=>{result.rest=document.querySelector('#coords .here')?.textContent||'';done();},200);}
  },20);
 }catch(e){result.error=String(e&&e.stack||e);done();}};
 wait();
},100));
"""


def test_the_cursor_reading_follows_the_pointer_while_it_moves(tmp_path):
    """The status bar names the point under the pointer while the pointer is still moving, not
    only once it rests (the owner's report of 2 December 2026): moved across a drawn shell in
    steps 20 ms apart, the reading changes several times before the pointer stops, and names the
    last point once it rests."""

    from tests.helpers.browser import before_first_draw

    browser = require_browser("the cursor reading")
    scene = _scene()
    _halved_shell(scene["bodies"][0])
    scene["bodies"][0].update(
        inside_doi_fraction=0.5,
        inside_doi_basis="sensitivity_doi_ip_index at most 0.4",
    )
    page = before_first_draw(render_scene_html(scene), CURSOR)
    result = browser_result(
        browser, tmp_path, page, "cursor-result", window="1400,900", budget_ms=4000
    )
    assert "error" not in result, result["error"]
    moving = [reading for reading in result["readings"] if reading]
    assert len(set(moving)) >= 3, result["readings"]
    assert result["rest"] and result["rest"] != moving[0], result
