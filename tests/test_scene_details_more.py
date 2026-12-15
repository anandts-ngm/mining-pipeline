"""A picked feature's details in the 3-D view (the owner's request of 3 December 2026): its
essentials shown at once, everything else behind one More, closed until the reader opens it and
then kept open from one feature to the next; a deposit-hypothesis body's essentials are its
leading deposit model and barren ground with their weights, each said as its share of the
weight among the models its run scored, its evidence, rank, length, width,
thickness, depth below ground, height and volume, in English and in Mongolian, and nothing its
details held before is lost."""

from __future__ import annotations

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import (
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_node,
    viewer_scripts,
)
from tests.test_scene_search import _view

ESSENTIALS = r"""
const assert=require('node:assert/strict');
const lead={rank:2,model:'porphyry_cu_mo',label:'Porphyry Cu-Mo(-Au) stockwork',barren:false,support_ratio_vs_barren:6.4,factor_text:'6.4',relative_weight:0.2};
const barren={rank:1,model:'barren_lithology',label:'Barren rock unit',barren:true,support_ratio_vs_barren:1,factor_text:'1',relative_weight:0.44};
const deposit={run:'hypotheses',target:'ip IP3D-01',body:'IP3D-01',area:'BT-1',rank:6,ranked:9,method:'electrical',model:'ip: IP_3D',level:12,unit:'mV/V',
 level_basis:'the chargeable threshold the run recorded for the fit',cells:76,cell_m:25,volume_m3:1187500,depth_from_m:0,depth_to_m:76.6,
 vertical_extent_m:75,mean_vertical_thickness_m:46.3,plan_length_m:245.4,plan_width_m:166.4,long_axis_bearing_deg:160.7,
 leading:lead,top:barren,barren_weight:0.44,models:[barren,lead],evidence:'barren',glow:'positive',barren_first:true};
const details=SceneInspection.bodyDetails({name:'b',deposit},32648);
// A body its run ranks barren ground first for: its essentials, in this order.
assert.deepEqual(details.rows,[
 ['Leading deposit model','Porphyry Cu-Mo(-Au) stockwork, 20 % of the weight among the 2 models scored'],
 ['Barren ground','44 % of the weight among the 2 models scored, ranked first'],
 ['Evidence','support ratio 6.4 (faint glow)',{tag:'positive'}],
 ['Rank','6 of 9 in BT-1'],
 ['Length','245 m'],
 ['Width','166 m'],
 ['Thickness','46 m, mean vertical'],
 ['Depth below ground','0–76.6 m, top to base'],
 ['Height','75 m'],
 ['Volume','1,187,500 m³']]);
assert.deepEqual(SceneInspection.depositEssentials(deposit),details.rows);
// The rest, behind More: how it is drawn, the run's ranking, its size and depth in full, what
// it was drawn from, its runs and where it is.
assert.deepEqual(details.sections.map(s=>[s.title,!!s.open]),[['How it is drawn',true],['Deposit models',true],['Size and depth',true],
 ['Drawn from',true],['Runs',false],['Location',false]]);
const within=title=>Object.fromEntries(details.sections.find(s=>s.title===title).rows);
assert.equal(within('How it is drawn').Drawn,"Solid, as every deposit body is. In its leading deposit model's colour. Its run ranks barren ground above every deposit model, so barren ground is the likelier, which its label says; it glows by its support ratio all the same.");
assert.equal(within('How it is drawn')['Evidence (Kass and Raftery, 1995)'],'positive, a support ratio of 3 to 20: faint glow');
assert.equal(within('Deposit models').Rank,"6 of 9 in its area, by its leading deposit model's weighted support ratio against barren ground");
// The weights are said to rest on assumed starting weights, not to be a chance of a deposit.
assert.equal(within('Deposit models').Weights,"Each relative weight rests on the models' assumed starting weights (the licence's priors) as well as on the catalogue's drafted likelihoods; it is not a calibrated chance that a deposit exists.");
assert.deepEqual(details.sections.find(s=>s.title==='Deposit models').table.records.map(r=>[r.model,r.factor,r.weight]),
 [['Barren rock unit','reference (1)','0.44'],['Porphyry Cu-Mo(-Au) stockwork','6.4','0.20']]);
assert.deepEqual(Object.keys(within('Size and depth')),['Top depth','Base depth','Height','Mean vertical thickness','Volume','Cells','Plan length','Plan width','Long-axis bearing','Reading']);
assert.equal(within('Drawn from').Body,'IP3D-01');
assert.equal(within('Runs')['Deposit-hypotheses run'],'hypotheses');
assert.ok(Object.hasOwn(within('Location'),'CRS'));
// A body its run ranks a deposit model first for, outside every area, on a page written before
// 2 December 2026, which records no plan dimensions or height.
const solid={...deposit,area:null,barren_first:false,evidence:'strong',glow:'strong',barren_weight:0.1,leading:{...lead,factor_text:'58',relative_weight:0.7}};
for(const key of ['vertical_extent_m','mean_vertical_thickness_m','plan_length_m','plan_width_m','long_axis_bearing_deg'])delete solid[key];
const rows=Object.fromEntries(SceneInspection.bodyDetails({name:'b',deposit:solid},32648).rows);
assert.equal(rows['Leading deposit model'],'Porphyry Cu-Mo(-Au) stockwork, 70 % of the weight among the 2 models scored');
assert.equal(rows['Barren ground'],'10 % of the weight among the 2 models scored');
// A record that lists no models it was scored among says the weight alone.
assert.deepEqual(SceneInspection.depositEssentials({...solid,models:[]}).slice(0,2).map(r=>r[1]),['Porphyry Cu-Mo(-Au) stockwork, 70 %','10 %']);
// In Mongolian.
SceneI18n.set('mn');
assert.equal(SceneInspection.depositEssentials(solid)[1][1],'үнэлсэн 2 загварын нийт жингийн 10 %');
SceneI18n.set('en');
assert.equal(rows.Evidence,'support ratio 58 (bright glow)');
assert.equal(rows.Rank,'6 of 9 outside the detail areas');
assert.deepEqual([rows['Depth below ground'],rows.Volume,rows.Length,rows.Size],['0–76.6 m, top to base','1,187,500 m³',undefined,undefined]);
// An inversion shell: what it is, its threshold, the warning that it is left out of planning,
// its volume and top depth at once; its model and fit, and how its surface is drawn, behind More.
const shellBody={name:'ip',quantity:'chargeability',level:12,unit:'mV/V',scope:'ip-3d: IP_3D',fit_status:'FIT_TARGET_REACHED',
 doi_state:'computed',decision_use:'targeting',decision_basis:'fit reached',render_method:'marching cubes',display_cell_m:25,boundary_closure:'closed',
 planning_excluded:true,exclusion_reason:'diagnostic',
 volume_m3:2e6,depth_to_top_m:12.5,depth_to_base_m:80,doi_constrained_fraction:0.8,solid_pieces:{cell_m:25,cells:[128],depth_to_top_m:[12.5],depth_to_base_m:[80]}},
 shell=SceneInspection.bodyDetails(shellBody,32648);
assert.deepEqual(shell.rows.map(r=>r[0]),['Type','Threshold','Status','Volume','Top depth','Base depth','Pieces drawn']);
assert.deepEqual(shell.sections.map(s=>[s.title,!!s.open]),[['Model and fit',true],['How it is drawn',true],['Location',false]]);
assert.deepEqual(shell.sections[0].rows.map(r=>r[0]),['Model','Fit','DOI state','DOI coverage','Decision use','Decision basis','Exclusion reason']);
assert.deepEqual(shell.sections[1].rows.map(r=>r[0]),['Surface','Display cell','Surface limits']);
// A magnetic shell its model's sensitivity ensemble draws: the share of it all nine inversions
// agree on at once, how certain it is in full behind More.
const agreement={members:9,level:0.01,volume_m3:1e6,core_volume_m3:3.4e5,widest_volume_m3:2e6,all_members_share:0.34,mean_agreement:0.7,basis:'model cells'};
const certainBody={name:'mag',quantity:'susceptibility',level:0.01,unit:'SI',volume_m3:1e6,depth_to_top_m:30,member_agreement:agreement},certain=SceneInspection.bodyDetails(certainBody,32648);
assert.deepEqual(certain.rows.at(-1),['Certainty','All 9 ensemble inversions agree on 34 % of its volume']);
assert.equal(certain.sections[0].title,'How certain the body is');
// A coincidence: how much, where and how sure at once; its two bodies, how it is drawn and what
// its models support behind More.
const side=(id,unit)=>({id,model:'m',heading:{},level:1,unit,level_basis:'P90',cells:1,volume_m3:1e6});
const coincidenceBody={name:'C1',quantity:'coincidence',decision_use:'targeting',coincidence:{cells:32,cell_m:25,volume_m3:5e5,pieces:2,
 depth_to_top_m:20,elevation_top_m:900,magnetic_share:0.4,chargeable_share:0.3,inside_both_doi_share:0.9,magnetic_body:side('G01','SI'),chargeable_body:side('IP3D-01','mV/V')}},coincidence=SceneInspection.bodyDetails(coincidenceBody,32648);
assert.deepEqual(coincidence.rows.map(r=>r[0]),['Type','Volume','Top depth','Share of the magnetic body','Share of the chargeable body','Share inside both depths of investigation']);
assert.deepEqual(coincidence.sections.map(s=>s.title),['Magnetic body','Chargeable body','How it is drawn','Model and fit','Location']);
// In Mongolian: no English but the data names and units.
SceneI18n.set('mn');
const english=/[A-Za-z]{3,}/;
const shown=SceneInspection.bodyDetails({name:'b',deposit},32648);
for(const text of [SceneI18n.t('More'),...shown.rows.flatMap(([label,item])=>[SceneI18n.t(label),item]),...shown.sections.map(s=>SceneI18n.t(s.title))])
 assert.ok(!english.test(text),`left in English: ${text}`);
for(const band of ['weak','positive','strong','very strong']){
 const [,text,extra]=SceneInspection.bodyDetails({name:'b',deposit:{...deposit,glow:band}},32648).rows.find(row=>row[0]==='Evidence');
 for(const words of [text,extra.tag])assert.ok(!english.test(words),`left in English: ${words}`);}
for(const text of Object.values(Object.fromEntries(SceneInspection.bodyDetails({name:'b',deposit:solid},32648).rows)))assert.ok(!english.test(text),`left in English: ${text}`);
for(const [label,text] of SceneInspection.bodyDetails(certainBody,32648).rows.filter(r=>r[0]==='Certainty'))for(const words of [SceneI18n.t(label),text])assert.ok(!english.test(words),`left in English: ${words}`);
for(const title of [shellBody,coincidenceBody].flatMap(body=>SceneInspection.bodyDetails(body,32648).sections).map(s=>SceneI18n.t(s.title)))assert.ok(!english.test(title),`left in English: ${title}`);
"""


def test_a_deposit_body_s_essentials_come_first_and_the_rest_is_kept_behind_more(tmp_path):
    node = require_node("a deposit body's essentials")
    scripts = viewer_scripts("scene_inspection.js")
    run_node(node, tmp_path, scripts + ESSENTIALS, name="essentials.cjs", timeout=20)


PAGE = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try{
  const panel=document.getElementById('feature-inspector');
  const read=()=>{const more=panel.querySelector(':scope>details.more');return {
   essentials:[...panel.querySelectorAll(':scope>dl>dt')].map(dt=>dt.textContent),
   shown:panel.querySelector(':scope>dl').getBoundingClientRect().height>0,
   outside:panel.querySelectorAll(':scope>details:not(.more)').length,
   more:more&&[more.querySelector(':scope>summary').textContent,more.open,[...more.querySelectorAll(':scope>details')].map(d=>[d.querySelector(':scope>summary').textContent,d.open])],
   hidden:more&&!more.querySelector(':scope>details').checkVisibility()};};
  const deposit=k=>'body:'+S.bodies.findIndex(b=>b.deposit&&b.deposit.body==='B'+k);
  inspector.inspect(deposit(0));result.first=read();
  // Opened, More stays open from one feature to the next, a hole's among them, and through a
  // change of language; closed, it stays closed.
  panel.querySelector(':scope>details.more>summary').click();
  inspector.inspect(deposit(4));result.second=read();
  inspector.inspect('hole:0');result.hole=read();
  document.querySelector('[data-language="mn"]').click();result.mongolian=read();
  document.querySelector('[data-language="en"]').click();
  panel.querySelector(':scope>details.more>summary').click();
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
  inspector.inspect(deposit(1));result.closed=read();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='more-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""

DEPOSIT_SECTIONS = [
    ["How it is drawn", True],
    ["Deposit models", True],
    ["Size and depth", True],
    ["Drawn from", True],
    ["Runs", False],
    ["Location", False],
]


def test_the_details_show_the_essentials_and_keep_the_rest_behind_one_more(tmp_path):
    browser = require_browser("the details' More")
    view = _view()
    for body in view["bodies"]:
        if body.get("deposit", {}).get("body") in {"B0", "B4"}:
            body["deposit"] |= {
                "vertical_extent_m": 140.0,
                "mean_vertical_thickness_m": 64.0,
                "plan_length_m": 250.0,
                "plan_width_m": 100.0,
                "long_axis_bearing_deg": 90.0,
            }
    page = before_first_draw(render_scene_html(view), PAGE)
    result = browser_result(
        browser, tmp_path, page, "more-result", window="1400,900", budget_ms=6000, timeout=90
    )
    assert "error" not in result, result["error"]
    first = result["first"]
    assert first["essentials"] == [
        "Leading deposit model",
        "Barren ground",
        "Evidence",
        "Rank",
        "Length",
        "Width",
        "Thickness",
        "Depth below ground",
        "Height",
        "Volume",
    ]
    # A body of a page written before 2 December 2026 has no plan dimensions.
    assert result["closed"]["essentials"][4:] == ["Depth below ground", "Volume"]
    assert first["shown"] is True
    # Every section is inside the one More, closed when the page opens, each section with its
    # own open or closed state inside it, out of sight until More is opened.
    assert first["outside"] == 0
    assert first["more"] == ["More", False, DEPOSIT_SECTIONS]
    assert first["hidden"] is True
    assert result["second"]["more"] == ["More", True, DEPOSIT_SECTIONS]
    assert result["second"]["hidden"] is False
    hole = result["hole"]
    assert hole["outside"] == 0 and hole["more"][:2] == ["More", True]
    assert ["Collar details", False] in hole["more"][2]
    mongolian = result["mongolian"]
    assert mongolian["more"][:2] == ["Бусад мэдээлэл", True]
    assert result["closed"]["more"] == ["More", False, DEPOSIT_SECTIONS]
