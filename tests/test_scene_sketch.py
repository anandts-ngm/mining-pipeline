"""The hole sketch in the 3-D view: a collar placed on the ground, a straight hole turned, tilted
and lengthened, the stretches of it inside the bodies shown read from their cells, and whether
the hole passes or breaks each rule its drill calculation holds a hole to that the view can read
(the rigs it declared and the licence; the collar's slope is the calculation's to read, and the
panel gives its limit), read by the calculation whose proposed holes are aimed at the region the
hole names, and said in one line before the download; the holes downloaded as the list the
drill calculation scores under ``designs.declared``; in English and in Mongolian."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.drilling.contracts import Rig
from mining_pipeline.engine.workflows.drill_declared import DECLARED_HOLE_KEYS, check_declared
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import cell_mask
from mining_pipeline.products.scene_sites import collar_rules
from tests.helpers.browser import (
    FIRST_DRAW,
    browser_result,
    require_browser,
    require_node,
    run_node,
    viewer_scripts,
)
from tests.helpers.proposed import RIGS, drill_run, with_rigs
from tests.helpers.scenes import _scene

SKETCH = Path(__file__).parents[1] / "src/mining_pipeline/products/viewer/scene_sketch.ts"
EPSG = 32649
#: A rig drilling no steeper than 80 degrees and holding no HQ capacity, which drills no HQ hole.
NO_HQ: dict[str, Any] = {
    "name": "R80", "capacities_m": {"NQ": 500}, "wireline_rope_m": 600,
    "maximum_inclination_deg": 80.0,
}  # fmt: skip
#: A rig its supplier rates from 45 degrees, which the second run declared.
LF90: dict[str, Any] = {"name": "LF90", "capacities_m": {"HQ": 600}, "wireline_rope_m": 1000,
        "minimum_inclination_deg": 45.0}  # fmt: skip


def test_the_sketch_writes_the_keys_the_drill_calculation_reads():
    keys = re.search(
        r"const HOLE_KEYS = \[([^\]]+)\] as const;", SKETCH.read_text(encoding="utf-8")
    )
    assert keys and tuple(json.loads(f"[{keys.group(1)}]")) == DECLARED_HOLE_KEYS


def test_the_sketch_takes_a_rig_for_a_hole_as_rig_accepts_does(tmp_path):
    """The rigs a run declared, as the view carries them, drill exactly the holes ``Rig.accepts``
    lets them drill: the bound of each, flatter, steeper or longer, is the calculation's."""

    node = require_node("the hole sketch's rig rule")
    declared = [*RIGS, NO_HQ]
    run = with_rigs(drill_run(tmp_path / "rigs", 0.0, 0.0, epsg=EPSG), declared)
    (rules,) = collar_rules([run])
    holes = [
        (dip, length)
        for dip in (-45.0, -59.99, -60.0, -75.0, -80.0, -80.01, -90.0)
        for length in (0.1, 800.0, 800.01, 1300.0, 1300.01, 2000.0)
    ]
    script = (
        viewer_scripts("scene_sketch.js")
        + f"const rigs={json.dumps(rules['rigs'])},holes={json.dumps(holes)};"
        + "console.log(JSON.stringify(holes.map(([dip,length])=>SceneSketch.rigsFor(rigs,dip,"
        + "length).map(k=>!k.flatter&&!k.steeper&&!k.longer))));"
    )
    taken = json.loads(run_node(node, tmp_path, script).stdout)
    rigs = [Rig(**item) for item in declared]
    assert taken == [[rig.accepts("HQ", -dip, length) for rig in rigs] for dip, length in holes]
    assert any(any(row) for row in taken) and not all(all(row) for row in taken)


def _proposed(hole_id: str, run: str, region: str, tier: str) -> dict:
    """A proposed vertical hole outside the licence, of drill run ``run`` aimed at ``region``."""

    proposal = {
        "drill_run": run, "value_run": None, "design_id": f"{region}-0001", "region_id": region,
        "candidate": "programme", "tier": tier, "deposit_body": None, "rank": 1, "drawn": 1,
        "rank_basis": "programme", "best": True, "hole_class": None, "hit_fraction": 0.0,
        "deviated_hit_fraction": 0.0, "expected_target_m": 0.0, "intervals": [],
    }  # fmt: skip
    return {
        "id": hole_id, "label": hole_id, "title": hole_id, "e": -150, "n": 150, "z": 0,
        "e1": -150, "n1": 150, "z1": -100, "depth_m": 100, "azimuth_deg": 0, "dip_deg": -90,
        "kind": "proposed", "proposal": proposal,
    }  # fmt: skip


def _runs(tmp_path: Path) -> tuple[Path, Path]:
    """Two drill runs: ``drill-a`` with the rigs of ``RIGS``, ``drill-b`` with a rig rated from
    45 degrees."""

    a = drill_run(tmp_path / "drill-a", 0.0, 0.0, epsg=EPSG)
    b = drill_run(tmp_path / "drill-b", 200.0, 0.0, epsg=EPSG)
    return with_rigs(a), with_rigs(b, [LF90])


def _view(runs: tuple[Path, Path]) -> dict:
    """Flat ground at RL 0 west of easting 100 rising at one in two east of it, over a body of
    10 m cells 100 m square in plan from 20 m to 80 m deep, in a licence 200 m square; with a
    target hole of the first drill run and a deposit-body hole of the second, and each run's
    rules. The view's ground is not either run's terrain."""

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
    scene["collar_rules"] = collar_rules(list(runs))
    scene["bounds"] = {
        "emin": -200,
        "emax": 300,
        "nmin": -200,
        "nmax": 200,
        "zmin": -100,
        "zmax": 100,
    }
    scene["boundary"] = [[[-100, -100], [100, -100], [100, 100], [-100, 100], [-100, -100]]]
    body = scene["bodies"][0]
    for key in ("vertices", "faces"):
        body.pop(key)
    body["cell_mask"] = cell_mask(np.ones((6, 10, 10), bool), (-50.0, -50.0, -80.0), 10.0)
    scene["drillholes"] = [
        _proposed("AR-01", "drill-a", "TV01", "target"),
        _proposed("AR-DB01", "drill-b", "DB01", "deposit body"),
    ]
    return scene


def _rigs(run: Path, dip: float, length: float) -> list[str]:
    """The rigs the drill calculation of ``run`` drills an HQ hole of ``dip`` and ``length`` with
    (``Rig.accepts``)."""

    equipment = json.loads((run.parents[4] / "config/equipment/rigs.json").read_text("utf-8"))
    rigs = [Rig(**item) for item in equipment["rigs"]]
    return [rig.name for rig in rigs if rig.accepts("HQ", round(-dip, 6), length)]


#: Run once the first frame is drawn and the body's cells read: the sketch opened, a collar
#: placed and moved to the west of the body, the hole set by its fields and read before it is
#: aimed at a region, then aimed and read for an inclined and a vertical hole with each rule its
#: drill calculation holds it to, a second hole east of the licence read by the run whose region
#: it is aimed at, and the download caught.
CHECKS = r"""
decoderReady.then(() => new Promise(next => {const wait=()=>{draw();if(three.pending()!==0){setTimeout(wait,20);return;}next();};wait();})).then(async () => {
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 const panel=document.getElementById('sketch-panel'),text=()=>panel.textContent;
 const click=q=>{canvas.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,clientX:q.x,clientY:q.y}));canvas.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:q.x,clientY:q.y}));};
 const set=(id,value,event='change')=>{const input=document.getElementById(id);input.value=String(value);input.dispatchEvent(new Event(event));draw();};
 const rows=()=>[...panel.querySelectorAll('#sketch-preview tbody tr')].map(row=>[...row.cells].map(cell=>cell.textContent));
 const facts=()=>Object.fromEntries([...panel.querySelectorAll('#sketch-preview dt')].map(dt=>[dt.textContent,dt.nextElementSibling.textContent]));
 // The layers' cells are read the first time a collar stands on them: the preview waits.
 const settled=async()=>{for(let k=0;k<200&&/Reading…|Уншиж байна…/.test(text());k++){await new Promise(next=>setTimeout(next,10));draw();}
  const verdict=document.getElementById('sketch-verdict');return {facts:facts(),verdict:verdict?verdict.textContent:null};};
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
  result.first=await settled();
  const inclined=rows();
  check(inclined.length===1&&inclined[0][0]==='Chargeability ≥ 12.5 mV/V','the inclined hole crosses the body: '+JSON.stringify(inclined));
  result.inclined=inclined[0].slice(1);
  set('sketch-length-value',300,'input');
  check(facts()['Licence boundary']==='Collar inside; the trace leaves the licence in plan','a longer hole leaves the licence');
  const drawn=sketch.drawings();
  check(drawn.length===1&&drawn[0].current&&drawn[0].sleeves.length===1&&drawn[0].dashes.length===15,'the hole is drawn with its sleeve and dashes: '+JSON.stringify(drawn.map(d=>[d.sleeves.length,d.dashes.length])));
  set('sketch-length-value',200,'input');
  // The download waits for the region, which the reader picks from the regions of every
  // tier the view's proposed holes are aimed at.
  check(document.getElementById('sketch-download').disabled,'no download without a region');
  const offered=[...document.querySelectorAll('#sketch-regions option')].map(o=>[o.value,o.textContent]);
  check(JSON.stringify(offered)===JSON.stringify([['TV01','drill-a'],['DB01','drill-b']]),'every tier is offered: '+JSON.stringify(offered));
  set('sketch-region','TV01','input');set('sketch-region','TV01');
  result.aimed=await settled();
  check(!document.getElementById('sketch-download').disabled,'a hole with its region can be downloaded');
  // Steeper, the hole is one both rigs drill; longer, one rig, then none.
  set('sketch-dip-value',-70,'input');
  result.steep=await settled();
  set('sketch-length-value',1000,'input');result.long=await settled();
  set('sketch-length-value',1500,'input');result.longer=await settled();
  set('sketch-east',10);set('sketch-dip-value',-90,'input');set('sketch-length-value',100,'input');
  const vertical=rows();
  check(vertical.length===1,'the vertical hole crosses the body once: '+JSON.stringify(vertical));
  result.vertical=vertical[0].slice(1);
  // Shorter than the body's top, the hole crosses nothing.
  set('sketch-length-value',15,'input');
  check(!rows().length&&text().includes('Crosses none of the shells and bodies shown.'),'a short hole crosses nothing');
  set('sketch-east',-60);set('sketch-dip-value',-45,'input');set('sketch-length-value',200,'input');
  // A second hole on the steep ground east of the licence takes the first one's angles and
  // region, and is read by the first run.
  document.getElementById('sketch-new').click();
  click(project(200,0,50));
  set('sketch-east',200);set('sketch-north',0);
  result.beyond=await settled();
  check(result.beyond.facts['Collar RL']==='50.0 m on the view\'s ground','the second collar on the slope: '+JSON.stringify(result.beyond));
  // Aimed at the deposit body, it is read by the run that proposed it.
  set('sketch-region','DB01','input');set('sketch-region','DB01');
  result.body=await settled();
  check(document.getElementById('sketch-hole').options.length===2,'both holes are listed');
  // Mongolian: the panel's words change; the ids, the region and the numbers do not.
  document.querySelector('[data-language="mn"]').click();draw();
  check(panel.querySelector('.head b').textContent==='Цооногийн ноорог','the panel in Mongolian: '+panel.querySelector('.head b').textContent);
  result.mongolian=await settled();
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


def test_a_hole_sketched_in_the_view_reads_its_drill_calculations_rules_and_downloads(tmp_path):
    browser = require_browser("the hole sketch in the 3-D view")
    a, b = _runs(tmp_path)
    page = render_scene_html(_view((a, b)))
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
        budget_ms=8000,
        timeout=90,
    )
    assert result.get("passed"), result
    # From (-60, 0) east at 45 degrees down, the hole meets the body's top 20 m deep, 28.3 m
    # along it, and leaves through its base 80 m deep, 113.1 m along; a vertical hole crosses
    # from 20 m to 80 m both along it and below the collar.
    assert result["inclined"] == ["28.3–113.1", "20.0–80.0"]
    assert result["vertical"] == ["20.0–80.0", "20.0–80.0"]

    # Aimed at no region yet, the hole is read by no drill calculation: its rules are not read,
    # though the licence is.
    unread = (
        "No drill calculation's proposed holes in this view are aimed at the region the hole names"
    )
    assert result["first"]["facts"] == {
        "Drill calculation": unread,
        "Collar RL": "0.0 m on the view's ground",
        "Collar slope": unread,
        "Rigs": "The view holds no record of the run's rigs",
        "Licence boundary": "Collar inside; the whole trace inside in plan",
    }
    assert result["first"]["verdict"] == (
        "As sketched: collar slope not read, rigs not read, inside the licence."
    )
    # Aimed at the first run's target, it is read by that run: the collar's slope is the
    # calculation's to read, at its 15-degree limit; no rig of the run drills a hole as flat as
    # -45 degrees.
    limit = "Read by the drill calculation, which holds a collar to at most 15°"
    assert _rigs(a, -45.0, 200.0) == []
    assert result["aimed"]["facts"] == {
        "Drill calculation": "drill-a, whose region the hole is aimed at",
        "Collar RL": "0.0 m on the view's ground",
        "Collar slope": limit,
        "Rigs": "None at HQ: C1300 flatter than -60°; C1800G flatter than -60°",
        "Licence boundary": "Collar inside; the whole trace inside in plan",
    }
    assert result["aimed"]["verdict"] == (
        "As sketched: collar slope not read, no rig can drill -45° (flatter than -60°), "
        "inside the licence."
    )
    # At -70 degrees both rigs drill it; 1000 m long, only the one drilling 1300 m of HQ; 1500 m
    # long, neither: each as Rig.accepts finds it.
    for read, length, rigs, said in (
        (result["steep"], 200.0, "C1300, C1800G drill it at HQ", "drilled by C1300, C1800G"),
        (result["long"], 1000.0, "C1800G drill it at HQ", "drilled by C1800G"),
        (
            result["longer"],
            1500.0,
            "None at HQ: C1300 longer than its 800 m; C1800G longer than its 1300 m",
            "no rig can drill 1500 m of HQ (at most 1300 m)",
        ),
    ):
        assert read["facts"]["Rigs"] == rigs
        assert ", ".join(_rigs(a, -70.0, length)) in rigs
        assert f", {said}, " in read["verdict"]
    # The second hole, east of the licence on the view's ground at RL 50, is read by the first
    # run, whose region it is aimed at.
    beyond = result["beyond"]
    assert beyond["facts"]["Drill calculation"] == "drill-a, whose region the hole is aimed at"
    assert beyond["facts"]["Collar slope"] == limit
    assert beyond["verdict"] == (
        "As sketched: collar slope not read, no rig can drill -45° (flatter than -60°), "
        "collar outside the licence."
    )
    # Aimed at the second run's deposit body, it is read by that run and its rig rated from 45
    # degrees.
    assert _rigs(b, -45.0, 200.0) == ["LF90"]
    assert result["body"]["facts"] == {
        "Drill calculation": "drill-b, whose region the hole is aimed at",
        "Collar RL": "50.0 m on the view's ground",
        "Collar slope": limit,
        "Rigs": "LF90 drill it at HQ",
        "Licence boundary": "Collar outside the licence",
    }
    assert result["body"]["verdict"] == (
        "As sketched: collar slope not read, drilled by LF90, collar outside the licence."
    )
    # In Mongolian the rows and the line are the dictionary's; the run, rig and core size are
    # data and stay as recorded.
    mongolian = result["mongolian"]
    assert list(mongolian["facts"]) == [
        "Өрөмдлөгийн тооцоо",
        "Амсрын өндөр",
        "Амсрын налуу",
        "Өрмийн машинууд",
        "Тусгай зөвшөөрлийн хил",
    ]
    assert mongolian["facts"]["Өрмийн машинууд"] == "LF90 үүнийг HQ хэмжээгээр өрөмдөнө"
    assert re.search("[\u0400-\u04ff]", mongolian["facts"]["Амсрын налуу"]), mongolian
    assert mongolian["verdict"].startswith("Ноорог ёсоор: амсрын налуу уншигдаагүй")
    assert re.fullmatch(
        r"Inspection_test_Sketched_Holes_EPSG32649_\d{4}-\d{2}-\d{2}\.json", result["name"]
    )
    holes = json.loads(result["file"])
    check_declared(holes)
    assert [list(hole) for hole in holes] == [[*DECLARED_HOLE_KEYS, "region_id", "basis"]] * 2
    first_hole, second_hole = holes
    assert {key: first_hole[key] for key in DECLARED_HOLE_KEYS} == {
        "hole_id": "SK-01",
        "easting": -60,
        "northing": 0,
        "azimuth_deg": 90,
        "dip_deg": -45,
        "length_m": 200,
    }
    assert (first_hole["region_id"], second_hole["region_id"]) == ("TV01", "DB01")
    assert second_hole["hole_id"] == "SK-02"
    assert (second_hole["easting"], second_hole["northing"]) == (200, 0)
    assert (second_hole["azimuth_deg"], second_hole["dip_deg"], second_hole["length_m"]) == (
        90,
        -45,
        200,
    )
    assert first_hole["basis"].startswith(
        "Sketched in the 3-D view of Inspection test (run fixture) on "
    )
