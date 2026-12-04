"""How the 3-D view's details panel sets out a feature (the owner's decisions of 4 December 2026):
its figures in tabular figures with their units muted; a deposit body's band of evidence as a
tag; the standing note that a deposit body, a shell and a drill or trench design are
exploration information, not a Mineral Resource, which a drilled hole does not carry; and copy
buttons beside a feature's identifier and a point's coordinates, which copy them and say so in a
toast; in English and in Mongolian."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import (
    SRC_PRODUCTS,
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_node,
)
from tests.test_scene_colour_bars import colour_bar_view

DESIGNS = r"""
const assert=require('node:assert/strict');
// A drill calculation's hole and trench carry the note and their ids; a drilled hole carries its
// id and no note.
const proposal={tier:'target',rank:1,drawn:3,hit_fraction:0.5,intervals:[],drill_run:'drill-r1',design_id:'D1',region_id:'R1',candidate:'programme'};
const proposed=SceneInspection.drillDetails({id:'PH-1',kind:'proposed',e:512345.5,n:4812345.25,z:1210,azimuth_deg:90,dip_deg:-60,depth_m:300,proposal},32648);
assert.deepEqual([proposed.id,proposed.exploration],['PH-1',true]);
const trench=SceneInspection.proposedTrenchDetails({id:'TR-1',run:'drill-r1',design_id:'T1',region_id:'R1',ground_kind:'target',length_m:80,azimuth_deg:45,crossing_fraction:0.4});
assert.deepEqual([trench.id,trench.exploration],['TR-1',true]);
const drilled=SceneInspection.drillDetails({id:'DH-1',kind:'historical',e:1,n:2,z:3,depth_m:100,azimuth_deg:0,dip_deg:-90},32648);
assert.deepEqual([drilled.id,drilled.exploration],['DH-1',false]);
"""


def test_a_drill_or_trench_design_carries_the_exploration_note_and_a_drilled_hole_does_not(
    tmp_path,
):
    node = require_node("the designs' details")
    scripts = "".join(
        (SRC_PRODUCTS / "viewer" / name).read_text(encoding="utf-8")
        for name in ("scene_i18n.js", "scene_inspection.js")
    )
    run_node(node, tmp_path, scripts + DESIGNS, name="designs.cjs", timeout=20)


PAGE = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 try{
  let copied=null;Object.defineProperty(navigator,'clipboard',{value:{writeText:text=>{copied=text;return Promise.resolve();}},configurable:true});
  const panel=document.getElementById('feature-inspector');
  const row=label=>[...panel.querySelectorAll(':scope>dl>dt')].find(dt=>dt.textContent===label)?.nextElementSibling;
  const note=()=>{const box=panel.querySelector(':scope>.callout');return box&&[box.getAttribute('role'),box.textContent,box.querySelector('scene-icon')?.getAttribute('name')];};
  // A deposit body: its evidence a tag before its Bayes factor, its volume's unit muted, its
  // figures tabular, the standing note under its heading, a button to copy its id.
  inspector.inspect('body:2');await sleep(50);
  const evidence=row('Evidence'),tag=evidence.querySelector('.tag'),volume=row('Volume');
  result.deposit=[evidence.textContent,tag&&[tag.textContent,getComputedStyle(tag).backgroundColor,getComputedStyle(tag).borderRadius],
   [...volume.querySelectorAll('.unit')].map(u=>[u.textContent,getComputedStyle(u).color]),getComputedStyle(volume).fontVariantNumeric,getComputedStyle(volume).color,note()];
  const heading=panel.querySelector('.inspection-header h2'),idButton=heading.querySelector('button.copy');
  result.id=[heading.textContent,idButton?.dataset.copy,idButton?.getAttribute('aria-label')];
  idButton.click();await sleep(50);result.copied=[copied,document.querySelector('#toasts .toast-message')?.textContent];
  // An inversion shell carries the note too; its threshold's unit is muted.
  inspector.inspect('body:7');await sleep(50);result.shell=[note(),[...row('Threshold').querySelectorAll('.unit')].map(u=>u.textContent)];
  // A drilled hole: no note; its collar's easting and northing each with a button that copies
  // the bare figures; a sentence quoted from its record left whole, its units unmuted.
  holes[0].h.path_basis='Nominal straight path, vertical, to 305.9 m';
  inspector.inspect('hole:0');await sleep(50);
  const path=row('Display trajectory');result.sentence=[path.textContent,path.querySelectorAll('.unit').length,path.childNodes.length];
  const easting=row('Easting').querySelector('button.copy'),northing=row('Northing').querySelector('button.copy');
  result.hole=[note(),easting?.dataset.copy,northing?.dataset.copy,easting?.getAttribute('aria-label'),panel.querySelector('.inspection-header h2 button.copy')?.dataset.copy];
  northing.click();await sleep(50);result.northing=[copied,document.querySelector('#toasts .toast-message').textContent,document.querySelectorAll('#toasts .toast').length];
  // A toast closes on its close button.
  document.querySelector('#toasts .toast button').click();result.closed=document.querySelectorAll('#toasts .toast').length;
  // In Mongolian.
  SceneI18n.set('mn');await sleep(50);inspector.inspect('body:3');await sleep(50);
  result.mongolian=[note()[1],panel.querySelector('.inspection-header h2 button.copy').getAttribute('aria-label'),row('Нотолгоо')?.textContent??[...panel.querySelectorAll(':scope>dl>dd .tag')].map(t=>t.parentElement.textContent)[0]];
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='details-result';out.textContent=JSON.stringify(result);document.body.append(out);
},500));
"""


def test_the_details_set_out_figures_evidence_the_exploration_note_and_copy_buttons(tmp_path):
    browser = require_browser("the details' presentation")
    page = before_first_draw(render_scene_html(colour_bar_view()), PAGE)
    result = browser_result(
        browser, tmp_path, page, "details-result", window="1400,900", budget_ms=10000, timeout=120
    )
    assert "error" not in result, (result.get("error"), result)
    note = ["note", "Exploration information, not a Mineral Resource", "info-sign"]
    # A deposit body: its band of evidence a tag in Blueprint's gray 1 before its Bayes factor;
    # its volume's unit in the muted text's gray beside its figures in the text's light gray,
    # in tabular figures; the standing note under its heading.
    assert result["deposit"] == [
        "positive Bayes factor 9.5 (faint glow)",
        ["positive", "rgb(95, 107, 124)", "4px"],
        [["m³", "rgb(171, 179, 191)"]],
        "tabular-nums",
        "rgb(246, 247, 249)",
        note,
    ]
    # Its id is copied from beside its heading, and a toast says so.
    assert result["id"] == ["B2 · Porphyry Cu-Mo(-Au) stockwork", "B2", "Copy the identifier"]
    assert result["copied"] == ["B2", "Copied B2"]
    assert result["shell"] == [note, ["mV/V"]]
    # A drilled hole has no note; its collar's coordinates are copied as bare figures, each
    # toast stacked over the last until closed.
    assert result["hole"] == [None, "600", "200", "Copy the coordinate", "ZHDH2601"]
    assert result["sentence"] == ["Nominal straight path, vertical, to 305.9 m", 0, 1]
    assert result["northing"] == ["200", "Copied 200", 2]
    assert result["closed"] == 1
    assert result["mongolian"] == [
        "Хайгуулын мэдээлэл; ашигт малтмалын баялаг (Mineral Resource) биш",
        "Дугаарыг хуулах",
        "сул Байесийн фактор 1.8 (гэрэлтэхгүй)",
    ]
