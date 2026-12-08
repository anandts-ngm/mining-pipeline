"""The hole sketch in the 3-D view: a collar placed on the ground, a straight hole turned, tilted
and lengthened, the stretches of it inside the bodies shown read from the drawn surfaces, the
licence boundary and the collar's slope read by the drill calculation's own rules, and the holes
downloaded as the list the drill calculation scores under ``designs.declared``; in English and
in Mongolian."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import fields
from pathlib import Path

import numpy as np

from mining_pipeline.core.drilling.contracts import TrajectorySearch
from mining_pipeline.core.drilling.planning import SLOPE_BASELINE_M
from mining_pipeline.engine.workflows.drill_declared import DECLARED_HOLE_KEYS, check_declared
from mining_pipeline.products.image_kinds import ImageKind
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import ground_image
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene

SKETCH = Path(__file__).parents[1] / "src/mining_pipeline/products/viewer/scene_sketch.ts"


def test_the_sketch_reads_the_drill_calculations_own_rules():
    """The baseline the slope is read across, the steepest collar and the keys a declared hole
    states are the drill calculation's, not copies that could drift from them."""

    text = SKETCH.read_text(encoding="utf-8")
    baseline = re.search(r"const SLOPE_BASELINE_M = ([\d.]+), MAXIMUM_SLOPE_DEG = ([\d.]+);", text)
    keys = re.search(r"const HOLE_KEYS = \[([^\]]+)\] as const;", text)
    assert baseline and keys
    assert float(baseline.group(1)) == SLOPE_BASELINE_M
    steepest = {each.name: each.default for each in fields(TrajectorySearch)}
    assert float(baseline.group(2)) == steepest["maximum_terrain_slope_deg"]
    assert tuple(json.loads(f"[{keys.group(1)}]")) == DECLARED_HOLE_KEYS


def _box(west: float, south: float, top: float, east: float, north: float, bottom: float):
    """A closed box's eight corners and twelve outward triangles."""

    corners = np.array(
        [[x, y, z] for z in (bottom, top) for y in (south, north) for x in (west, east)], "<f4"
    )
    faces = np.array(
        [[0, 2, 1], [1, 2, 3], [4, 5, 6], [5, 7, 6], [0, 1, 4], [1, 5, 4],
         [2, 6, 3], [3, 6, 7], [0, 4, 2], [2, 4, 6], [1, 3, 5], [3, 7, 5]],
        "<u4",
    )  # fmt: skip
    return corners, faces


def _proposed(hole_id: str, run: str, region: str, tier: str, limit: float) -> dict:
    """A proposed vertical hole outside the licence, of drill run ``run`` aimed at ``region``,
    whose run took no collar steeper than ``limit`` degrees."""

    proposal = {
        "drill_run": run, "value_run": None, "design_id": f"{region}-0001", "region_id": region,
        "candidate": "programme", "tier": tier, "deposit_body": None, "rank": 1, "drawn": 1,
        "rank_basis": "programme", "best": True, "hole_class": None, "hit_fraction": 0.0,
        "deviated_hit_fraction": 0.0, "expected_target_m": 0.0, "intervals": [],
        "slope_limit_deg": limit,
    }  # fmt: skip
    return {
        "id": hole_id, "label": hole_id, "title": hole_id, "e": -150, "n": 150, "z": 0,
        "e1": -150, "n1": 150, "z1": -100, "depth_m": 100, "azimuth_deg": 0, "dip_deg": -90,
        "kind": "proposed", "proposal": proposal,
    }  # fmt: skip


def _view() -> dict:
    """Flat ground at RL 0 west of easting 100 rising at one in two east of it, over a closed
    body 100 m square in plan from 20 m to 80 m deep, in a licence 200 m square; with a target
    hole of one drill run, which took no collar steeper than 12 degrees, and a deposit-body hole
    of another, which took collars up to 30 degrees."""

    scene = _scene()
    nx, ny, extent = 51, 41, [-200, -200, 300, 200]
    east = np.linspace(-200, 300, nx)
    ground = np.maximum(0.0, 0.5 * (east - 100.0))
    scene["terrain"] = {
        "nx": nx,
        "ny": ny,
        "extent": extent,
        "z": base64.b64encode(np.tile(ground, ny).astype("<f4").tobytes()).decode(),
        "observed_valid": [True] * (nx * ny),
        "derived_interpolated": [False] * (nx * ny),
        "min": 0.0,
        "max": float(ground.max()),
    }
    # The view draws its ground only under a map draped on it.
    colours = np.zeros((2, 4, 4), np.uint8)
    colours[...] = (90, 140, 200, 255)
    scene["surfaces"] = [
        {
            "name": "Hillshade",
            "extent": extent,
            **ground_image(colours, extent, kind=ImageKind.PICTURE),
        }
    ]
    scene["bounds"] = {
        "emin": -200,
        "emax": 300,
        "nmin": -200,
        "nmax": 200,
        "zmin": -100,
        "zmax": 100,
    }
    scene["boundary"] = [[[-100, -100], [100, -100], [100, 100], [-100, 100], [-100, -100]]]
    corners, faces = _box(-50, -50, -20, 50, 50, -80)
    scene["bodies"][0].update(
        name="Test IP body",
        vertices=base64.b64encode(corners.tobytes()).decode(),
        faces=base64.b64encode(faces.tobytes()).decode(),
    )
    scene["drillholes"] = [
        _proposed("AR-01", "drill-a", "TV01", "target", 12.0),
        _proposed("AR-DB01", "drill-b", "DB01", "deposit body", 30.0),
    ]
    return scene


#: Run once the first frame is drawn: the sketch opened, a collar placed and moved to the west of
#: the body, the hole set by its fields, its preview read for an inclined and a vertical hole, a
#: second hole on the steep ground read against each run's slope limit, and the download caught.
CHECKS = r"""
decoderReady.then(() => new Promise(next => setTimeout(next, 0))).then(async () => {
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 const panel=document.getElementById('sketch-panel'),text=()=>panel.textContent;
 const click=q=>{canvas.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,clientX:q.x,clientY:q.y}));canvas.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:q.x,clientY:q.y}));};
 const set=(id,value,event='change')=>{const input=document.getElementById(id);input.value=String(value);input.dispatchEvent(new Event(event));draw();};
 const rows=()=>[...panel.querySelectorAll('#sketch-preview tbody tr')].map(row=>[...row.cells].map(cell=>cell.textContent));
 const facts=()=>Object.fromEntries([...panel.querySelectorAll('#sketch-preview dt')].map(dt=>[dt.textContent,dt.nextElementSibling.textContent]));
 try{
  SceneI18n.set('en');draw();
  check(!document.getElementById('tool-sketch').hidden,'a view in a licence grid offers the sketch');
  document.getElementById('tool-measure').click();
  document.getElementById('tool-sketch').click();
  check(!panel.hidden&&document.getElementById('measure-panel').hidden,'opening the sketch closes the tape');
  check(text().includes('Click the ground to place the collar.'),'the sketch asks for a collar: '+text());
  document.querySelector('[data-view="plan"]').click();draw();
  click(project(-60,0,0));
  check(document.getElementById('feature-inspector').hidden,'the click that places a collar opens no details');
  check(sketch.declared().length===1&&sketch.declared()[0].hole_id==='SK-01','a hole is placed: '+JSON.stringify(sketch.declared()));
  check(text().includes('Click a point to aim the hole at it'),'the sketch asks where to aim');
  // Aiming at a point on the ground level with the collar is refused: a hole goes down.
  click(project(40,0,0));
  check(text().includes('Aim at a point below the collar.'),'aiming level is refused: '+text());
  set('sketch-east',-60);set('sketch-north',0);
  set('sketch-azimuth-value',90,'input');set('sketch-dip-value',-45,'input');set('sketch-length-value',200,'input');
  const inclined=rows();
  check(inclined.length===1&&inclined[0][0]==='Chargeability ≥ 12.5 mV/V','the inclined hole crosses the body: '+JSON.stringify(inclined));
  result.inclined=inclined[0].slice(1);
  let read=facts();
  check(read['Collar RL']==='0.0 m on the view\'s ground','the collar RL: '+JSON.stringify(read));
  check(read['Licence boundary']==='Collar inside; the whole trace inside in plan','the trace inside the licence: '+JSON.stringify(read));
  // A hole aimed at no region yet is read against the strictest run's limit.
  check(read['Slope at the collar']==='0.0° across 25 m: within the 12° limit','the flat collar: '+JSON.stringify(read));
  set('sketch-length-value',300,'input');
  check(facts()['Licence boundary']==='Collar inside; the trace leaves the licence in plan','a longer hole leaves the licence');
  const drawn=sketch.drawings();
  check(drawn.length===1&&drawn[0].current&&drawn[0].sleeves.length===1&&drawn[0].dashes.length===15,'the hole is drawn with its sleeve and dashes: '+JSON.stringify(drawn.map(d=>[d.sleeves.length,d.dashes.length])));
  set('sketch-east',0);set('sketch-dip-value',-90,'input');set('sketch-length-value',100,'input');
  const vertical=rows();
  check(vertical.length===1,'the vertical hole crosses the body once: '+JSON.stringify(vertical));
  result.vertical=vertical[0].slice(1);
  // Shorter than the body's top, the hole crosses nothing.
  set('sketch-length-value',15,'input');
  check(!rows().length&&text().includes('Crosses none of the shells and bodies shown.'),'a short hole crosses nothing');
  set('sketch-east',-60);set('sketch-dip-value',-45,'input');set('sketch-length-value',200,'input');
  // The download waits for the region, which the reader picks from the regions of every
  // tier the view's proposed holes are aimed at.
  check(document.getElementById('sketch-download').disabled,'no download without a region');
  const offered=[...document.querySelectorAll('#sketch-regions option')].map(o=>[o.value,o.textContent]);
  check(JSON.stringify(offered)===JSON.stringify([['TV01','drill-a'],['DB01','drill-b']]),'every tier is offered: '+JSON.stringify(offered));
  set('sketch-region','TV01','input');set('sketch-region','TV01');
  check(!document.getElementById('sketch-download').disabled,'a hole with its region can be downloaded');
  // A second hole on the steep ground east of the licence takes the first one's angles and region.
  document.getElementById('sketch-new').click();
  click(project(200,0,50));
  set('sketch-east',200);set('sketch-north',0);
  read=facts();
  check(read['Licence boundary']==='Collar outside the licence','the second collar outside: '+JSON.stringify(read));
  check(read['Collar RL']==='50.0 m on the view\'s ground','the second collar on the slope: '+JSON.stringify(read));
  result.steep=read['Slope at the collar'];
  // Aimed at the deposit body, it is read against the limit of the run that proposed it.
  set('sketch-region','DB01','input');set('sketch-region','DB01');
  result.body=facts()['Slope at the collar'];
  check(document.getElementById('sketch-hole').options.length===2,'both holes are listed');
  // Mongolian: the panel's words change; the ids, the region and the numbers do not.
  document.querySelector('[data-language="mn"]').click();draw();
  check(panel.querySelector('.head b').textContent==='Цооногийн ноорог','the panel in Mongolian: '+panel.querySelector('.head b').textContent);
  check(Object.keys(facts()).includes('Амсар дахь налуу'),'the preview in Mongolian: '+JSON.stringify(facts()));
  document.querySelector('[data-language="en"]').click();draw();
  let caught=null;
  HTMLAnchorElement.prototype.click=function(){caught=[this.download,this.href];};
  document.getElementById('sketch-download').click();
  check(caught,'the download is offered');
  result.name=caught[0];result.file=await (await fetch(caught[1])).text();
  // Closing the sketch draws no hole; opening the tape closes it.
  document.getElementById('tool-sketch').click();
  check(!sketch.drawings().length&&!sketch.labels().length,'a closed sketch draws no hole');
  document.getElementById('tool-sketch').click();
  check(sketch.drawings().length===2,'the holes are kept for when the sketch opens again');
  document.getElementById('tool-measure').click();
  check(panel.hidden,'opening the tape closes the sketch');
  check(canvas.getContext('webgl2').getError()===0,'no WebGL error');
  result.passed=true;
 }catch(error){result.error=String(error&&error.stack||error);}
 const output=document.createElement('pre');output.id='sketch-result';output.textContent=JSON.stringify(result);document.body.append(output);
});
"""


def test_a_hole_sketched_in_the_view_previews_its_crossings_and_downloads_as_declared(tmp_path):
    browser = require_browser("the hole sketch in the 3-D view")
    page = render_scene_html(_view())
    assert page.count(FIRST_DRAW) == 1
    path = tmp_path / "sketch.html"
    path.write_text(page.replace(FIRST_DRAW, FIRST_DRAW + CHECKS), encoding="utf8")
    result = browser_result(
        browser,
        tmp_path,
        path.read_text(encoding="utf8"),
        "sketch-result",
        path=path,
        window="1200,900",
        budget_ms=5000,
        timeout=60,
    )
    assert result.get("passed"), result
    # From (-60, 0) east at 45 degrees down, the hole meets the body's top 20 m deep, 28.3 m
    # along it, and leaves through its base 80 m deep, 113.1 m along; a vertical hole crosses
    # from 20 m to 80 m both along it and below the collar.
    assert result["inclined"] == ["28.3–113.1", "20.0–80.0"]
    assert result["vertical"] == ["20.0–80.0", "20.0–80.0"]
    # East of easting 100 the ground rises one in two: atan(0.5) is 26.6 degrees, steeper than
    # the 12 degrees of the run whose target TV01 the hole is aimed at, within the 30 degrees of
    # the run whose body DB01 it is aimed at next.
    assert result["steep"] == "26.6° across 25 m: steeper than the 12° limit"
    assert result["body"] == "26.6° across 25 m: within the 30° limit"
    assert re.fullmatch(
        r"Inspection_test_Sketched_Holes_EPSG32649_\d{4}-\d{2}-\d{2}\.json", result["name"]
    )
    holes = json.loads(result["file"])
    check_declared(holes)
    assert [list(hole) for hole in holes] == [[*DECLARED_HOLE_KEYS, "region_id", "basis"]] * 2
    first, second = holes
    assert {key: first[key] for key in DECLARED_HOLE_KEYS} == {
        "hole_id": "SK-01",
        "easting": -60,
        "northing": 0,
        "azimuth_deg": 90,
        "dip_deg": -45,
        "length_m": 200,
    }
    assert (first["region_id"], second["region_id"]) == ("TV01", "DB01")
    assert second["hole_id"] == "SK-02" and (second["easting"], second["northing"]) == (200, 0)
    assert (second["azimuth_deg"], second["dip_deg"], second["length_m"]) == (90, -45, 200)
    assert first["basis"].startswith(
        "Sketched in the 3-D view of Inspection test (run fixture) on "
    )
