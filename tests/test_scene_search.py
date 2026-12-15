"""The 3-D view's search box: part of an id or a name lists the holes, trenches, deposit bodies,
IP lines, features and areas that match, the closest first, as the reader types; the arrow keys,
Enter and Escape work it; a choice shows the feature's layer, opens its details and frames it;
its words are in Mongolian, the ids as recorded."""

from __future__ import annotations

import json

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import (
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_product_script,
)


def test_matches_rank_an_exact_id_before_a_prefix_a_word_and_a_part(tmp_path):
    node = require_node("the search box's matching")
    items = [
        {"key": "a", "name": "NU26ZHDH2601b", "kind": "Hole"},
        {"key": "b", "name": "ZHDH2601", "kind": "Hole"},
        {"key": "c", "name": "ZHDH26011", "kind": "Hole"},
        {"key": "d", "name": "Line ZHDH2601", "kind": "IP line"},
        {"key": "e", "name": "B7", "kind": "Body", "also": ["zhdh2601 target"]},
        {"key": "f", "name": "Ulaan Del", "kind": "Area"},
        {"key": "g", "name": "Café", "kind": "Area"},
    ]
    checks = f"""
const items={json.dumps(items)};
const keys=query=>SceneSearch.matches(items,query).map(item=>item.key);
console.log(JSON.stringify({{exact:keys('zhdh2601'),spaced:keys('  ZHDH2601 '),word:keys('del'),accent:keys('cafe'),none:keys('qqq'),empty:keys('')}}));
"""
    result = run_product_script(node, tmp_path, "viewer/scene_search.js", checks)
    found = json.loads(result.stdout.strip().splitlines()[-1])
    # Equal, then starting with it, then a word starting with it, then holding it; another word
    # the item is found by ranks below its own name.
    assert found["exact"] == ["b", "c", "d", "e", "a"]
    assert found["spaced"] == found["exact"]
    assert found["word"] == ["f"] and found["accent"] == ["g"]
    assert found["none"] == [] and found["empty"] == []


def _view() -> dict:
    from tests.test_scene_deposit_glow import _scene

    scene = _scene()
    scene["focus_areas"] = [
        {"name": "West", "bounds": [-1000, -500, 0, 500], "elevation_m": 0},
        {"name": "East", "bounds": [0, -500, 1000, 500], "elevation_m": 0},
    ]
    scene["drillholes"] = [
        {"id": "ZHDH2601", "kind": "historical", "area": "East", "e": 600.0, "n": 200.0, "z": 0.0,
         "e1": 600.0, "n1": 200.0, "z1": -150.0, "depth_m": 150.0, "azimuth_deg": 0.0, "dip_deg": -90.0},
    ]  # fmt: skip
    scene["overlays"] = [
        {"name": "IP lines", "category": "context", "label_role": "line", "visible_default": False,
         "classes": [{"key": "line", "colour": [0.6, 0.4, 0.9], "label": "IP line", "count": 1}],
         "rings": [{"pts": [[-800.0, -300.0], [-800.0, 300.0]], "cls": "line", "label": "L-04"}]},
    ]  # fmt: skip
    return scene


CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 try{
  const input=document.getElementById('search'),list=document.getElementById('search-results');
  const key=name=>input.dispatchEvent(new KeyboardEvent('keydown',{key:name,bubbles:true,cancelable:true}));
  const type=text=>{input.focus();input.value=text;input.dispatchEvent(new Event('input'));};
  const options=()=>[...list.querySelectorAll('[role=option]')].map(o=>[o.querySelector('.name').textContent,o.querySelector('small').textContent]);
  result.box=[input.getAttribute('role'),input.getAttribute('aria-label'),input.placeholder,input.getAttribute('aria-controls'),list.getAttribute('role'),list.getAttribute('aria-label')];
  // A deposit body by its id: listed as the reader types, the closest first.
  type('b3');result.typed=[input.getAttribute('aria-expanded'),list.hidden,options()[0]];
  key('ArrowDown');result.marked=[input.getAttribute('aria-activedescendant'),list.querySelector('[aria-selected=true] .name').textContent];
  key('Enter');await sleep(100);
  const target=camera.target;
  result.body=[list.hidden,input.value,panels.open,document.getElementById('feature-inspector').dataset.feature,Math.round(target[0]+O[0]),Math.round(target[1]+O[1])];
  // A hole whose layer is off: switched on, its details opened, framed.
  const tick=document.querySelector('#hud input[data-holes="East"]');tick.checked=false;tick.dispatchEvent(new Event('change'));
  type('zhdh');result.holeOption=options()[0];key('Enter');await sleep(100);
  result.hole=[tick.checked,document.getElementById('feature-inspector').dataset.feature,Math.round(camera.target[0]+O[0]),Math.round(camera.target[1]+O[1])];
  // An IP line of an outline layer that opens hidden.
  type('l-04');result.lineOption=options()[0];key('Enter');await sleep(100);
  result.line=[overlayVisible[0],document.querySelector('#hud input[data-ov="0"]').checked,document.getElementById('feature-inspector').dataset.feature];
  // An area: the view goes to it as Go to does.
  type('east');result.areaOption=options()[0];list.querySelector('[role=option]').click();await sleep(50);result.area=document.getElementById('goto').value;
  // Nothing matching; Escape closes the list and, again, empties the box, and closes nothing else.
  type('qqq');result.none=[list.querySelectorAll('[role=option]').length,list.textContent];
  panels.show('details');key('Escape');result.escape=[list.hidden,input.value,panels.open];key('Escape');result.cleared=[input.value,panels.open];
  // In Mongolian: the box's words and the kinds; the ids as recorded.
  SceneI18n.set('mn');type('b3');result.mongolian=[input.getAttribute('aria-label'),input.placeholder,options()[0],list.getAttribute('aria-label')];
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='search-result';out.textContent=JSON.stringify(result);document.body.append(out);
},500));
"""


def test_the_search_box_finds_a_feature_shows_it_and_opens_its_details(tmp_path):
    browser = require_browser("the search box")
    page = before_first_draw(render_scene_html(_view()), CHECKS)
    result = browser_result(
        browser, tmp_path, page, "search-result", window="1400,900", budget_ms=10000, timeout=120
    )
    assert "error" not in result, result["error"]
    assert result["box"] == [
        "combobox",
        "Search the view",
        "Find a hole, trench, body or line",
        "search-results",
        "listbox",
        "Matches",
    ]
    # A deposit body's rank, short model name and support ratio tell it from a body of the same
    # id; its run ranks the model first on evidence too weak to glow, and ranks it among the bodies
    # outside every detail area, which its label says.
    assert result["typed"] == [
        "true",
        False,
        ["B3", "Deposit-hypothesis body · #4 outside the areas · Porphyry Cu-Mo · SR 1.8 (weak)"],
    ]
    assert result["marked"] == ["search-option-0", "B3"]
    # The fourth body lies at easting 0 (720 m east of the first, 240 m apart), at the middle of
    # the frame, its details open.
    assert result["body"][:4] == [True, "B3", "details", "body:3"]
    assert abs(result["body"][4]) <= 1 and abs(result["body"][5]) <= 1
    assert result["holeOption"] == ["ZHDH2601", "Historical drill hole · East"]
    assert result["hole"][:2] == [True, "hole:0"]
    assert abs(result["hole"][2] - 600) <= 1 and abs(result["hole"][3] - 200) <= 1
    assert result["lineOption"] == ["L-04", "IP line"]
    assert result["line"] == [True, True, "overlay:0:0"]
    assert result["areaOption"] == ["East", "Area"] and result["area"] == "1"
    assert result["none"] == [0, "No feature matches"]
    assert result["escape"] == [True, "qqq", "details"]
    assert result["cleared"] == ["", "details"]
    assert result["mongolian"] == [
        "Харагдацаас хайх",
        "Цооног, суваг, биет эсвэл шугам хайх",
        ["B3", "Ордын таамаглалын биет · #4 талбайнуудаас гадна · Порфирын Cu-Mo · SR 1.8 (сул)"],
        "Олдсон зүйлс",
    ]
