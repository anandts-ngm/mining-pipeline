"""The 3-D view's legend draws one colour bar for each fixed scale the shells shown are coloured
on, from the numbers the pipeline wrote: the scale's colours, a tick at each decade, a tick at
each level shown and a marker at the level of the shell whose details are open. The IP sections
open each on its own stretch, as the IP packages draw them, and the reader can put them on the
same scale as their quantity's shells, which swaps their images and their legend; in English and
in Mongolian."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd

from mining_pipeline.products import color_ramps
from mining_pipeline.products.ip_section_display import line_section
from mining_pipeline.products.licence_scene import section_layers
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import shell_colour, shell_scale_place
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_deposit_glow import ball_cells
from tests.test_scene_search import _view

#: The shells the view adds to the search box's seven deposit bodies: quantity, level, unit,
#: area, centre and whether the shell opens shown.
SHELLS = (
    ("chargeability", 12.5, "mV/V", "East", (300.0, 250.0, -150.0), True),
    ("chargeability", 30.0, "mV/V", "East", (520.0, 250.0, -150.0), True),
    ("susceptibility", 0.01, "SI", "West", (-500.0, 250.0, -150.0), True),
    ("resistivity", 3000.0, "ohm m", "East", (420.0, -250.0, -150.0), False),
)


def section_layers_of(chargeability=None) -> list[dict]:
    """A 2.5-D section on a line from (200, 100) to (600, 100), its 20 m cells' chargeability
    rising with depth from 2 to 60 mV/V (or ``chargeability`` of each cell's RL), inside the
    depth of investigation down to 140 m, its run's chargeable threshold 12.5 mV/V, hung from
    flat ground at 0 m and drawn as the IP package draws it (``line_section``)."""

    along, elevation = np.meshgrid(np.arange(10.0, 400.0, 20.0), np.arange(-190.0, 0.0, 20.0))
    charge = (
        np.geomspace(60.0, 2.0, elevation.shape[0])[:, None] * np.ones(along.shape)
        if chargeability is None
        else chargeability(elevation)
    )
    index = np.where(elevation > -150.0, 0.1, 0.9)
    cells = pd.DataFrame(
        {"along_m": along.ravel(), "elevation_m": elevation.ravel(), "depth_m": -elevation.ravel(),
         "cell_m": 20.0, "chargeability_mv_v": charge.ravel(),
         "resistivity_ohm_m": 100.0 * charge.ravel(), "doi_index": index.ravel(),
         "doi_dc_index": index.ravel()}
    )  # fmt: skip
    line = SimpleNamespace(
        line_id="L-07", run_id="run-l07", cells=cells, doi_threshold=0.4, bounds=None,
        electrode_from=0.0, electrode_to=400.0, chargeable_mv_v=12.5,
        stations=pd.DataFrame({"station_m": [0.0, 400.0], "easting": [200.0, 600.0], "northing": [100.0, 100.0]}),
    )  # fmt: skip
    section = line_section(line)
    layers = section_layers(line, section, lambda e, n: np.zeros(np.shape(e)), visible=True)
    for layer in layers:
        layer.update(area="East", category="ip")
    return layers


def colour_bar_view() -> dict:
    scene = _view()
    for quantity, level, unit, area, centre, shown in SHELLS:
        scene["bodies"].append(
            {"name": f"{quantity} {level}", "quantity": quantity, "level": level, "unit": unit,
             "level_kind": "absolute", "colour": list(shell_colour(quantity, level, unit)),
             "category": "magnetics" if quantity == "susceptibility" else "ip", "scope": f"{area} model",
             "scope_area": area, "scope_method": "3-D", "visible_default": shown,
             **shell_scale_place(quantity, level, unit), "cell_mask": ball_cells(centre)}
        )  # fmt: skip
    scene["shell_scales"] = {
        name: color_ramps.shell_scale_legend(name) for name in color_ramps.SHELL_SCALES
    }
    scene["textured"] = section_layers_of()
    return scene


CHECKS = r"""
const seenImages=[];{const own=Object.getOwnPropertyDescriptor(HTMLImageElement.prototype,'src');
 Object.defineProperty(HTMLImageElement.prototype,'src',{configurable:true,get(){return own.get.call(this);},set(value){seenImages.push(String(value));own.set.call(this,value);}});}
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 try{
  document.querySelector('[data-panel=legend]').click();
  const keys=()=>[...document.querySelectorAll('#legend-layers [data-legend],#legend-layers .entry:not([data-legend] .entry)')].map(e=>e.dataset.legend||'plain');
  const item=key=>document.querySelector(`#legend-layers [data-legend="${CSS.escape(key)}"]`);
  const bar=(host,name)=>host?.querySelector(`.scale-bar[data-scale="${name}"]`);
  const left=e=>+parseFloat(e.style.left).toFixed(2);
  const read=b=>b&&{decades:[...b.querySelectorAll('.scale-decades>span')].map(s=>[s.textContent,left(s)]),
   levels:[...b.querySelectorAll('.scale-levels>.level')].map(s=>[s.textContent,left(s),s.classList.contains('marked')]),
   marker:b.querySelector('.scale-marker')?left(b.querySelector('.scale-marker')):null,colours:getComputedStyle(b.querySelector('.ramp')).backgroundImage.match(/rgb\([^)]*\)/g).length,
   words:b.querySelector('.range').textContent,label:b.getAttribute('aria-label')};
  // The sections open each on its own stretch: the switch on, the stretched picture read and
  // not the one on the shells' scale, and the sections' own bar; then on the shells' scale for
  // the bars' checks below.
  const section=S.textured.findIndex(t=>t.group==='IP sections: chargeability');const stretchUri=S.textured[section].stretch_image;
  for(let k=0;k<100&&!seenImages.includes(stretchUri);k++){draw();await sleep(30);}
  result.opening=[sectionStretch,document.getElementById('section-stretch')?.checked,seenImages.includes(stretchUri),seenImages.includes(S.textured[section].image),
   item('group:IP sections: chargeability')?.querySelector('.range')?.textContent];
  document.getElementById('section-stretch').click();await sleep(300);draw();await sleep(300);
  result.keys=[...document.querySelectorAll('#legend-layers [data-legend]')].map(e=>e.dataset.legend);
  result.charge=read(bar(item('scale:chargeability'),'chargeability'));
  result.magnetic=read(bar(item('scale:susceptibility'),'susceptibility'));
  result.titles=['scale:chargeability','scale:susceptibility'].map(k=>item(k).querySelector('b').textContent);
  result.rows=[...item('scale:chargeability').querySelectorAll('.sw')].length;
  const sections=item('group:IP sections: chargeability');
  result.sections=[!!bar(sections,'chargeability'),sections.querySelector('small').textContent];
  result.switch=[!!document.getElementById('section-stretch'),document.getElementById('section-stretch')?.checked,document.getElementById('section-stretch')?.getAttribute('role')];
  // The details of the 12.5 mV/V shell: its level marked on the bar.
  inspector.inspect('body:7');await sleep(50);
  result.marked=read(bar(item('scale:chargeability'),'chargeability'));
  document.querySelector('#feature-inspector button[aria-label="Back to overview"]').click();await sleep(50);result.unmarked=read(bar(item('scale:chargeability'),'chargeability')).marker;
  // With both chargeability shells off in the tree, the sections' entry draws the bar itself.
  for(const i of [7,8]){const tick=document.querySelector(`#hud input[data-i="${i}"]`);tick.checked=false;tick.dispatchEvent(new Event('change'));}
  result.alone=[item('scale:chargeability'),!!bar(item('group:IP sections: chargeability'),'chargeability')];
  // The resistivity shell shown: its scale's bar joins, the decades its own.
  const rho=document.querySelector('#hud input[data-i="10"]');rho.checked=true;rho.dispatchEvent(new Event('change'));
  result.resistivity=read(bar(item('scale:resistivity'),'resistivity'));
  // Each section on its own stretch: the switch swaps the image drawn and the legend.
  result.before=[seenImages.includes(S.textured[section].image),seenImages.includes(stretchUri)];
  const flip=document.getElementById('section-stretch');flip.focus();flip.click();await sleep(300);draw();await sleep(300);
  result.after=[sectionStretch,seenImages.includes(stretchUri),document.getElementById('section-stretch').checked,document.activeElement?.id,
   !!bar(item('group:IP sections: chargeability'),'chargeability'),item('group:IP sections: chargeability').querySelector('.range')?.textContent,textured[section].status];
  document.getElementById('section-stretch').click();await sleep(50);result.back=[sectionStretch,textured[section].status!=='ready'||seenImages.filter(s=>s===S.textured[section].image).length>=2];
  // A press on the scale's entry hides its shells, as any entry does.
  item('scale:susceptibility').click();result.pressed=[visible[9],item('scale:susceptibility')?.getAttribute('aria-pressed'),!!bar(item('scale:susceptibility'),'susceptibility')];
  item('scale:susceptibility').click();
  // In Mongolian.
  SceneI18n.set('mn');await sleep(50);
  result.mongolian=[item('scale:resistivity').querySelector('b').textContent,item('scale:susceptibility').querySelector('b').textContent,
   document.querySelector('#legend-layers label.switch span').textContent,bar(item('scale:susceptibility'),'susceptibility').querySelector('.range').textContent];
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='bars-result';out.textContent=JSON.stringify(result);document.body.append(out);
},500));
"""


def _left(position: float) -> float:
    return round(100 * position, 2)


def test_the_legend_draws_a_colour_bar_for_each_scale_shown(tmp_path):
    browser = require_browser("the legend's colour bars")
    page = before_first_draw(render_scene_html(colour_bar_view()), CHECKS)
    result = browser_result(
        browser, tmp_path, page, "bars-result", window="1400,900", budget_ms=12000, timeout=150
    )
    assert "error" not in result, result["error"]
    # One entry for each scale a shell shown is on (the resistivity shell opens hidden), in the
    # tree's order, the chargeability sections, the one IP section shown at opening (the
    # resistivity sections open hidden, as context), and the switch of their stretch after the
    # IP shells; the ground, which carries no image, has none.
    assert result["keys"] == [
        "deposits",
        "holes",
        "scale:susceptibility",
        "scale:chargeability",
        "group:IP sections: chargeability",
    ]
    opening = result["opening"]
    assert opening[:4] == [True, True, True, False], opening
    assert opening[4].endswith("mV/V · linear · plasma"), opening
    assert result["titles"] == ["Chargeability (2)", "Magnetic susceptibility (1)"]
    assert result["rows"] == 2
    place = {level: shell_scale_place(q, level, unit) for q, level, unit, *_ in SHELLS}
    charge = result["charge"]
    assert charge["decades"] == [["1", 0], ["10", 50], ["100", 100]]
    assert charge["levels"] == [
        ["12.5", _left(place[12.5]["scale_position"]), False],
        ["30", _left(place[30.0]["scale_position"]), False],
    ]
    assert charge["marker"] is None
    assert charge["colours"] == color_ramps.SHELL_BAR_COLOURS
    assert charge["words"] == "1 to 100 mV/V · log · plasma"
    assert charge["label"] == charge["words"]
    assert result["magnetic"]["decades"][0] == ["10⁻⁵", 0]
    assert result["magnetic"]["levels"] == [["0.01", 75, False]]
    assert result["magnetic"]["words"] == "0.00001 to 0.1 SI · log · geophysics rainbow"
    # The sections' entry leaves the bar to the shells' entry above it.
    assert result["sections"] == [False, "On the same scale as the shells above."]
    assert result["switch"] == [True, False, "switch"]
    marked = result["marked"]
    assert marked["marker"] == _left(place[12.5]["scale_position"])
    assert marked["levels"][0] == ["12.5", _left(place[12.5]["scale_position"]), True]
    assert result["unmarked"] is None
    assert result["alone"] == [None, True]
    assert result["resistivity"]["decades"] == [
        ["1", 0], ["10", 20], ["100", 40], ["1000", 60], ["10⁴", 80], ["10⁵", 100]
    ]  # fmt: skip
    assert result["resistivity"]["levels"] == [
        ["3000", _left(place[3000.0]["scale_position"]), False]
    ]
    assert result["before"] == [True, True]
    assert result["after"][:5] == [True, True, True, "section-stretch", False]
    assert result["after"][5].endswith("mV/V · linear · plasma")
    assert result["back"] == [False, True]
    assert result["pressed"] == [False, "false", False]
    assert result["mongolian"] == [
        "Хувийн цахилгаан эсэргүүцэл (1)",
        "Соронзон мэдрэх чадвар (1)",
        "Зүсэлт бүрийг өөрийн сунгалтаар",
        "0.00001–0.1 SI · логарифм · геофизикийн солонго",
    ]
