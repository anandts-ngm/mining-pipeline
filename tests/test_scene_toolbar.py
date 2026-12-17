"""The 3-D view's toolbar and panels: the controls grouped (the view, the tools, the language,
the documents, the Glossary and About), icon buttons named by their tooltips, every control still
doing what it did, the page opening as it did, a tooltip for the keyboard as well as the mouse,
the snapshot's title band in Blueprint's colours, and the panels' text readable over the
brightest ground. The action bar that opens the panels has its own tests
(test_scene_action_bar.py)."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene

CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={},toolbar=document.getElementById('toolbar'),tooltip=document.getElementById('tooltip');
 const done=()=>{const out=document.createElement('pre');out.id='toolbar-result';out.textContent=JSON.stringify(result);document.body.append(out);};
 const later=(ms,step)=>setTimeout(()=>{try{step();}catch(e){result.error=String(e&&e.stack||e);done();}},ms);
 const shownTip=()=>tooltip.hidden?null:[...tooltip.childNodes].map(node=>node.textContent);
 // A control's name as a screen reader gives it: its label where it has one, else its words.
 const name=b=>b.getAttribute('aria-label')||b.textContent.trim();
 const pose=()=>[+camera.yaw.toFixed(4),+camera.pitch.toFixed(4)];
 try{
  // The page opens with the layer tree beside the action bar, every group folded, the legend and
  // the overview map one press away, at the oblique angle.
  result.opening={open:[...document.querySelectorAll('#hud details')].filter(d=>d.open).length,legend:document.getElementById('legend').checkVisibility(),
   minimap:document.getElementById('minimap').checkVisibility(),panels:!hud.hidden&&panels.open==='layers',pose:pose()};
  // The controls in their groups, each named: by its words, or an icon button by its tooltip.
  result.groups=[...toolbar.querySelectorAll('.group')].map(g=>[...g.querySelectorAll('button')].map(b=>b.id||b.dataset.view||b.dataset.language));
  // The toolbar's own buttons, not the one inside Go to that shows its choice.
  const shown=[...toolbar.querySelectorAll('button:not(select>button)')].filter(b=>b.checkVisibility());
  result.names=shown.map(name);
  result.tips=shown.every(b=>SceneToolbar.tip(b).length>0);
  result.sizes=[...new Set(shown.map(b=>Math.round(b.getBoundingClientRect().height)))];
  result.iconWidths=[...new Set([...toolbar.querySelectorAll('button.icon,button.letter')].filter(b=>b.checkVisibility()).map(b=>Math.round(b.getBoundingClientRect().width)))];
  result.lead=[document.getElementById('toolbar-title').textContent,document.getElementById('goto').closest('label').checkVisibility()];
  result.shortcuts=[document.getElementById('view-reset').getAttribute('aria-keyshortcuts'),document.getElementById('dock-close').getAttribute('aria-keyshortcuts')];
  // Go to is as wide as its longest area's name, whichever area it shows.
  const goWidth=()=>Math.round(document.getElementById('goto').getBoundingClientRect().width);result.gotoWidth=[goWidth()];
  // The view presets, Reset and Go to.
  result.views={};
  for(const button of toolbar.querySelectorAll('[data-view]')){button.click();result.views[button.dataset.view]=pose();}
  document.getElementById('view-reset').click();result.reset=pose();
  const go=document.getElementById('goto');result.goto=[go.value,[...go.options].map(o=>o.textContent)];
  go.value='1';go.dispatchEvent(new Event('change'));result.gotoEast=camera.target[0]>0;result.gotoWidth.push(goWidth());
  document.getElementById('view-reset').click();
  // The tools: each tool's button pressed while its panel is open, the panel standing in the
  // middle of the part of the page the action bar and its panel leave free.
  const middle=element=>{const box=element.getBoundingClientRect();return Math.round((box.left+box.right)/2);};
  const tool=(id,panelId)=>{const b=document.getElementById(id),p=document.getElementById(panelId);b.click();const on=[b.getAttribute('aria-pressed'),p.checkVisibility()];result[id+'Middle']=middle(p);b.click();return [on,[b.getAttribute('aria-pressed'),p.checkVisibility()]];};
  result.slice=tool('tool-slice','slice-panel');result.measure=tool('tool-measure','measure-panel');result.sketch=tool('tool-sketch','sketch-panel');
  result.freeMiddle=Math.round((document.getElementById('dock').getBoundingClientRect().right+innerWidth)/2);
  // The snapshot: its title band in the toolbar's Blueprint dark gray 1.
  HTMLAnchorElement.prototype.click=function(){result.snapshot=this.download;const shot=new Image();
   shot.onload=()=>{const c=document.createElement('canvas');c.width=shot.width;c.height=shot.height;const ctx=c.getContext('2d');ctx.drawImage(shot,0,0);result.band=[...ctx.getImageData(shot.width-60,8,1,1).data].slice(0,3);};shot.src=this.href;};
  document.getElementById('tool-snapshot').click();
  const about=document.getElementById('about');document.getElementById('about-open').click();result.about=about.open;about.close();
  const glossary=document.getElementById('glossary');document.getElementById('glossary-open').click();
  result.glossary=[glossary.open,glossary.querySelectorAll('details.glossary-term').length>0];glossary.close();
  camera.rotate(120,-40);window.dispatchEvent(new KeyboardEvent('keydown',{key:'r'}));result.keyReset=pose();
  // The tooltip: at once for the keyboard's focus, under its control and inside the window.
  const reset=document.getElementById('view-reset');reset.focus();
  const box=tooltip.getBoundingClientRect(),own=reset.getBoundingClientRect();
  result.focusTip=[shownTip(),box.top>=own.bottom,box.left>=0&&box.right<=innerWidth,reset.matches(':focus-visible'),getComputedStyle(reset).outlineStyle];
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));result.escaped=shownTip();reset.blur();
  // After a rest under the pointer; leaving the control hides it.
  const aboutButton=document.getElementById('about-open');
  aboutButton.dispatchEvent(new PointerEvent('pointerover',{bubbles:true,pointerType:'mouse'}));result.atOnce=shownTip();
  later(600,()=>{result.rested=shownTip();
   aboutButton.dispatchEvent(new PointerEvent('pointerout',{bubbles:true,pointerType:'mouse',relatedTarget:document.body}));
   later(300,()=>{result.left=shownTip();
    // The language: its button pressed, the names in Mongolian.
    document.querySelector('[data-language="mn"]').click();
    result.mongolian=[...toolbar.querySelectorAll('[data-language]')].map(b=>b.getAttribute('aria-pressed')).concat(document.getElementById('dock-close').getAttribute('aria-label'),reset.getAttribute('aria-label'),SceneToolbar.tip(document.getElementById('tool-slice')));
    document.querySelector('[data-language="en"]').click();
    // A note coming into the tree, as a layer loads, moves none of its rows.
    document.getElementById('layers-display').open=true;
    const rows=()=>[...hud.querySelectorAll('summary,label')].filter(e=>e.checkVisibility()).map(e=>Math.round(e.getBoundingClientRect().top));
    const before=rows();document.getElementById('layer-status').textContent='Loading the layers switched on…';
    result.statusMoves=JSON.stringify(rows())!==JSON.stringify(before);result.statusShown=document.getElementById('layer-status').checkVisibility();
    done();});});
 }catch(e){result.error=String(e&&e.stack||e);done();}
},300));
"""


def _view():
    scene = _scene()
    scene["bounds"].update(emin=-1000, emax=1000, nmin=-500, nmax=500)
    scene["view_span_m"] = 2000
    scene["boundary"] = [[[-1000, -500], [1000, -500], [1000, 500], [-1000, 500], [-1000, -500]]]
    scene["focus_areas"] = [
        {"name": "West", "bounds": [-1000, -500, 0, 500]},
        {"name": "East", "bounds": [0, -500, 1000, 500]},
    ]
    scene["overlays"] = [
        {
            "name": "Areas",
            "category": "context",
            "classes": [{"key": "area", "colour": [0.9, 0.5, 0.1], "label": "Area", "count": 2}],
            "rings": [
                {"pts": [[-900, -400], [-100, -400], [-100, 400]], "cls": "area", "label": "West"}
            ],
        }
    ]
    return scene


def test_the_toolbar_groups_its_controls_and_every_one_still_works(tmp_path):
    browser = require_browser("the toolbar's controls")
    page = before_first_draw(render_scene_html(_view()), CHECKS)
    result = browser_result(browser, tmp_path, page, "toolbar-result", window="1400,900")
    assert "error" not in result, result["error"]
    assert result["opening"] == {
        "open": 0,
        "legend": False,
        "minimap": False,
        "panels": True,
        "pose": [0.6, 0.9],
    }
    assert result["groups"] == [
        ["plan", "n", "s", "e", "w", "oblique", "view-reset"],
        [
            "tool-slice",
            "tool-volume",
            "tool-measure",
            "tool-sketch",
            "tool-snapshot",
            "tool-snapshot-size",
        ],
        ["en", "mn"],
        ["copy-link", "link-views", "documents-open", "glossary-open", "about-open"],
    ]
    # From disk the page has no documents to offer, so their button stays hidden.
    assert result["names"] == [
        "Plan view, north up",
        "Look north",
        "Look south",
        "Look east",
        "Look west",
        "Oblique view",
        "Back to the opening view",
        "Slice",
        "Measure",
        "Sketch",
        "Snapshot",
        "Save a larger snapshot, for print",
        "EN",
        "MN",
        "Copy a link to this view",
        "Link views: views of this coordinate system open in this browser follow one another's camera",
        "Glossary: what the view's words mean",
        "About this view",
    ]
    assert result["tips"] is True
    # Blueprint's small controls: 24 px high, an icon or compass letter as wide.
    assert result["sizes"] == [24] and result["iconWidths"] == [24]
    assert result["lead"] == ["Inspection test", True]
    assert result["shortcuts"] == ["R", "H"]
    first, second = result["gotoWidth"]
    assert first == second > 40, result["gotoWidth"]
    assert result["views"] == {
        "plan": [0, 0],
        "n": [0, 1.5707],
        "s": [3.1416, 1.5707],
        "e": [1.5708, 1.5707],
        "w": [-1.5708, 1.5707],
        "oblique": [0.6, 0.9],
    }
    assert result["reset"] == [0.6, 0.9] and result["keyReset"] == [0.6, 0.9]
    assert result["goto"] == ["0", ["West", "East"]] and result["gotoEast"] is True
    assert result["slice"] == [["true", True], ["false", False]]
    assert result["measure"] == [["true", True], ["false", False]]
    assert result["sketch"] == [["true", True], ["false", False]]
    free = result["freeMiddle"]
    for tool in ("tool-slice", "tool-measure"):
        assert abs(result[f"{tool}Middle"] - free) <= 1, (tool, result[f"{tool}Middle"], free)
    assert result["snapshot"].startswith("Inspection_test_3D_View_")
    # Blueprint's dark gray 1, #1c2127, not the near-black of before.
    assert result["band"] == [28, 33, 39], result.get("band")
    assert result["about"] is True
    # The Glossary opens beside About, listing its terms.
    assert result["glossary"] == [True, True]
    tip, below, inside, visible, outline = result["focusTip"]
    assert tip == ["Back to the opening view", "R"] and below and inside
    assert visible is True and outline == "solid"
    assert result["escaped"] is None
    # The mouse waits a moment before the tooltip shows, and leaving takes it away.
    assert result["atOnce"] is None and result["rested"] == ["About this view"]
    assert result["left"] is None
    assert result["mongolian"] == [
        "false",
        "true",
        "Самбарыг хаах",
        "Анхны харагдац руу буцах",
        "Дурын өнцгийн огтлол, хэвтээ огтлол, эсвэл 3D загварыг тэдгээрийн аль нэг дээр эсвэл газраас доош тодорхой гүнд зурах",
    ]
    assert result["statusShown"] is True and result["statusMoves"] is False


CONTRAST = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={low:[]};
 try{
  // Every panel's text against its panel, the panel laid over white, the brightest ground a
  // panel can stand over, and over the backdrop's lightest slate.
  const parse=c=>{const m=c.match(/rgba?\(([^)]+)\)/);if(!m)return [0,0,0,0];const v=m[1].split(/[ ,\/]+/).filter(Boolean).map(Number);return [v[0],v[1],v[2],v.length>3?v[3]:1];};
  const over=(top,under)=>[0,1,2].map(i=>top[i]*top[3]+under[i]*(1-top[3]));
  const linear=c=>{c/=255;return c<=0.04045?c/12.92:((c+0.055)/1.055)**2.4;};
  const luminance=c=>0.2126*linear(c[0])+0.7152*linear(c[1])+0.0722*linear(c[2]);
  const ratio=(a,b)=>{const [x,y]=[luminance(a),luminance(b)].sort((p,q)=>q-p);return (x+0.05)/(y+0.05);};
  const ground=element=>{const layers=[];for(let e=element;e&&e!==document.documentElement;e=e.parentElement){const c=parse(getComputedStyle(e).backgroundColor);if(c[3]>0)layers.push(c);}return layers;};
  const backdrop=sceneStyle.backdrop_top.map(v=>v*255);
  function sample(where,element){if(!element||!element.checkVisibility())return;const text=parse(getComputedStyle(element).color),layers=ground(element);
   for(const [name,base] of [['white',[255,255,255]],['backdrop',backdrop]]){let under=base;for(const layer of layers.slice().reverse())under=over(layer,under);
    const r=ratio(text,under);result.checked=(result.checked||0)+1;if(r<4.5)result.low.push([where,name,+r.toFixed(2)]);}}
  document.getElementById('layers-geophysics').open=true;
  const body=document.querySelector('input[data-i="0"]');body.checked=true;body.dispatchEvent(new Event('change'));
  document.getElementById('view-reset').focus();
  updateStatus();
  // Each panel's text while the action bar shows that panel.
  for(const [panel,list] of [['layers',[['title','#toolbar-title'],['go to','#toolbar .goto span'],['button','#tool-slice'],['pressed','[data-language="en"]'],
   ['tooltip','#tooltip span'],['tooltip key','#tooltip kbd'],['panel title','#dock-title'],['group','#layers-geophysics>summary'],['method','#layers-ip>summary'],['row','#hud label.shell'],
   ['fact','#hud label.shell small'],['note','#hud .grpnote'],['heading','#hud .grpnote b'],['sub-heading','#hud .grp'],['status','#coords span'],['select','#goto']]],
   ['legend',[['legend title','#dock-title'],['legend entry','#legend-layers .entry'],['legend area','#legend-layers .entry small']]],
   ['map',[['map title','#dock-title'],['map note','#minimap .note']]]]){
   panels.show(panel);if(panel==='layers')document.getElementById('view-reset').focus();
   for(const [where,selector] of list)for(const element of document.querySelectorAll(selector))sample(where,element);}
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='contrast-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def test_the_panels_text_keeps_wcag_aa_contrast_over_any_ground(tmp_path):
    browser = require_browser("the panels' contrast")
    scene = _view()
    scene["bodies"][0]["scope_area"] = "West"
    page = before_first_draw(render_scene_html(scene), CONTRAST)
    result = browser_result(browser, tmp_path, page, "contrast-result", window="1400,900")
    assert "error" not in result, result["error"]
    assert result["checked"] > 30
    assert result["low"] == [], result["low"]
