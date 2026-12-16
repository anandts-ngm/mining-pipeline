"""The 3-D view's labels: no two overlap, an area's name goes before a deposit body's, a body's
before a line's and a line's before any other feature's, a label whose place is taken stands
beside its point or is left out, the ticks of each axis keep the round values that clear each
other, and a deposit body is labelled by its rank, its leading model's short name and that model's
weighted support ratio against barren ground, its full name on the label's hover and what its
model means after it. They are written in one sans-serif face over a halo, without boxes."""

from __future__ import annotations

import json

from mining_pipeline.products import glossary
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import (
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_product_script,
)
from tests.helpers.scenes import _scene
from tests.test_scene_isolation import cube_cells


def _label(text, x, y, rank, *, width=40, height=12, order=0, **extra):
    return {"text": text, "kind": "k", "x": x, "y": y, "width": width, "height": height, "rank": rank, "order": order, **extra}  # fmt: skip


def test_labels_take_their_places_by_rank_and_give_way_or_stand_aside(tmp_path):
    node = require_node("label placement")
    labels = {
        # An area's name and a deposit body's at one point: the area keeps the point, the body's
        # name stands above it.
        "area": _label("Area", 200, 200, 1),
        "body": _label("#1 Body", 200, 200, 2, beside=True),
        # A line's name at the same point has nowhere it may go: it is left out.
        "line": _label("Line", 200, 200, 5),
        # A feature's name clear of every other label is written.
        "feature": _label("Feature", 400, 300, 7),
        # A name under a panel over the view, or partly off the screen, is left out.
        "covered": _label("Covered", 40, 40, 1),
        "outside": _label("Outside", 595, 300, 1),
        # A measurement is the reader's own and is written whatever it covers.
        "measure": _label("A", 500, 300, 0, width=10),
    }
    checks = f"""
const labels={json.dumps(labels)};
const obstacles=[{{x0:0,y0:0,x1:100,y1:100}}];
const placed=SceneLabels.place(Object.values(labels),600,400,obstacles);
const names=Object.fromEntries(Object.entries(labels).map(([name,label])=>[label.text,name]));
console.log(JSON.stringify(placed.map(label=>[names[label.text],label.shift||null,SceneLabels.at(label)])));
"""
    result = run_product_script(node, tmp_path, "viewer/scene_labels.js", checks)
    placed = json.loads(result.stdout.strip().splitlines()[-1])
    order = [name for name, _, _ in placed]
    assert order == ["measure", "area", "body", "feature"], placed
    _, shift, (x, y) = placed[2]
    # Above its point by 1.4 of its height, clear of the area's name and the gap kept around it.
    assert shift == [0, -1.4] and x == 200 and abs(y - (200 - 1.4 * 12)) < 1e-9


def test_a_label_written_always_moves_to_a_clear_row_with_a_line_back_or_else_over_others(
    tmp_path,
):
    """Every deposit body's name is written at all times (the owner's requests of 2 and 7 December
    2026): one whose places beside its point are taken tries them twice and three times as far
    out, then the nearest clear place in the rows above and below its point out to REACH, a line
    leading back to the point from any place more than its height away. One that finds no clear
    place within REACH is written at its own place over the labels there; one whose places are
    all under a panel or partly off the screen is left out (it could not be read), and a label
    not written always is still left out where it finds no room."""

    node = require_node("label placement")
    labels = {
        "area": _label("Area", 200, 200, 1, width=300, height=120),
        # Every place beside its point, near and far, lies on the area's name: it moves to a
        # clear row beyond it, with a line back.
        "always": _label("#1 Body", 200, 200, 2, beside=True, always=True),
        # A small name covers the places beside this point; twice as far above is clear.
        "small": _label("Small", 450, 300, 1, width=60, height=30),
        "farther": _label("#5 Body", 450, 300, 2, order=4, beside=True, always=True),
        # The same without ``always``: left out.
        "given way": _label("#2 Body", 200, 200, 2, order=1, beside=True),
        # Under a panel and with no other place: left out, since it could not be read there.
        "panel": _label("#3 Body", 50, 50, 2, order=2, always=True),
        # Wholly off the screen at its own place: left out even though written always.
        "off": _label("#4 Body", 700, 200, 2, order=3, always=True),
    }
    crowded = {
        # A name that fills the screen leaves no clear place: the body's is written over it.
        "screen": _label("Screen", 300, 200, 1, width=600, height=400),
        "over": _label("#1 Body", 300, 200, 2, beside=True, always=True),
    }
    checks = f"""
const run=(labels,obstacles)=>{{
 const placed=SceneLabels.place(Object.values(labels),600,400,obstacles);
 const names=Object.fromEntries(Object.entries(labels).map(([name,label])=>[label.text,name]));
 return placed.map(label=>{{const [x,y]=SceneLabels.at(label);
  return [names[label.text],label.shift||null,!!label.leader,SceneLabels.leader(label),[x-label.width/2,y-label.height/2,x+label.width/2,y+label.height/2]];}});
}};
console.log(JSON.stringify({{open:run({json.dumps(labels)},[{{x0:0,y0:0,x1:100,y1:100}}]),crowded:run({json.dumps(crowded)},[]),reach:SceneLabels.REACH}}));
"""
    result = run_product_script(node, tmp_path, "viewer/scene_labels.js", checks)
    found = json.loads(result.stdout.strip().splitlines()[-1])
    placed = {name: rest for name, *rest in found["open"]}
    assert [name for name, *_ in found["open"]] == ["area", "small", "always", "farther"], found
    assert placed["area"][:3] == [None, False, None] and placed["small"][:3] == [None, False, None]
    assert placed["farther"][:2] == [[0, -2.8], True], placed

    shift, leader, line, (x0, y0, x1, y1) = placed["always"]
    area = (50, 140, 350, 260)
    assert shift is not None and leader is True, placed
    # Clear of the area's name and of the gap kept around every label.
    gap = 3
    assert x1 + gap <= area[0] or x0 - gap >= area[2] or y1 + gap <= area[1] or y0 - gap >= area[3]
    # The line runs from the body's point to the nearest point of its name's place, within REACH.
    start, end = line[:2], line[2:]
    assert (
        start == [200, 200]
        and x0 - 1e-9 <= end[0] <= x1 + 1e-9
        and y0 - 1e-9 <= end[1] <= y1 + 1e-9
    )
    assert 12 < ((end[0] - 200) ** 2 + (end[1] - 200) ** 2) ** 0.5 <= found["reach"]
    # The nearest such place: just below or above the area's name, not farther.
    assert min(abs(y0 - area[3]), abs(area[1] - y1)) <= gap + 12, placed

    assert [[name, *rest[:3]] for name, *rest in found["crowded"]] == [
        ["screen", None, False, None],
        ["over", None, False, None],
    ], found


def test_each_axis_keeps_the_round_ticks_that_clear_each_other(tmp_path):
    node = require_node("tick thinning")
    # Eleven ticks 10 pixels apart, each label 30 wide: every fifth clears the next, every second
    # does not.
    ticks = [_label(f"E {k}", 100 + 10 * k, 50, 10, width=30, index=k) for k in range(11)]
    checks = f"""
const ticks={json.dumps(ticks)};
console.log(JSON.stringify([SceneLabels.thin(ticks,t=>t.index),SceneLabels.thin(ticks.filter(t=>t.index%5===0),t=>t.index),
 SceneLabels.bySize(30,20),SceneLabels.bySize(40,20),SceneLabels.bySize(50,20)]));
"""
    result = run_product_script(node, tmp_path, "viewer/scene_labels.js", checks)
    step, spread, short, halfway, whole = json.loads(result.stdout.strip().splitlines()[-1])
    assert step == 5 and spread == 1
    # A line drawn 1.5 times its name's width across shows no name, 2 times half of it and 2.5
    # times its whole name.
    assert (short, halfway, whole) == (0, 0.5, 1)


def _deposit(rank: int, model: str, label: str, weight: float, area: str) -> dict:
    lead = {"rank": 1, "model": model, "label": label, "barren": False, "support_ratio_vs_barren": 30.0, "factor_text": "30", "relative_weight": weight}  # fmt: skip
    return {"run": "hyp", "target": f"t{rank}", "body": f"IP3D-0{rank}", "area": area, "rank": rank, "ranked": 3, "shown": True, "method": "electrical", "model": "ip", "level": 5.0, "unit": "mV/V", "level_basis": "P90", "cells": 10, "cell_m": 25.0, "volume_m3": 1.0, "depth_from_m": 0.0, "depth_to_m": 100.0, "leading": lead, "top": lead, "barren_weight": 0.1, "models": [lead]}  # fmt: skip


def _crowded_scene():
    """An area whose name sits where three deposit bodies and twenty short IP lines are labelled."""

    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    scene["bounds"].update(emin=-1000, emax=1000, nmin=-1000, nmax=1000, zmin=-200, zmax=20)
    scene["view_span_m"] = 2000
    scene["boundary"] = [
        [[-1000, -1000], [1000, -1000], [1000, 1000], [-1000, 1000], [-1000, -1000]]
    ]
    scene["focus_areas"] = [
        {"name": "Altan Jim", "bounds": [-200, -200, 200, 200], "elevation_m": 0}
    ]
    area = {"pts": [[-200, -200], [200, -200], [200, 200], [-200, 200], [-200, -200]], "cls": "Altan Jim", "label": "Altan Jim"}  # fmt: skip
    lines = [{"pts": [[-40, y], [40, y]], "cls": "line", "label": f"AJ-L{k}"} for k, y in enumerate(range(-190, 210, 20))]  # fmt: skip
    scene["overlays"] = [
        {
            "name": "Areas",
            "category": "context",
            "label_role": "area",
            "classes": [
                {"key": "Altan Jim", "colour": [0.1, 0.4, 0.2], "label": "Altan Jim", "count": 1}
            ],
            "rings": [area],
        },  # fmt: skip
        {
            "name": "IP lines",
            "category": "context",
            "label_role": "line",
            "classes": [
                {
                    "key": "line",
                    "colour": [0.9, 0.5, 0.2],
                    "label": "DC/IP line",
                    "count": len(lines),
                }
            ],
            "rings": lines,
        },  # fmt: skip
    ]
    models = [
        ("polymetallic_vein", "Polymetallic Ag-Pb-Zn(-Cu) vein or replacement", 0.37),
        ("porphyry_mo", "Porphyry Mo(-W-Cu) stockwork, low fluorine", 0.65),
        ("porphyry_mo", "Porphyry Mo(-W-Cu) stockwork, low fluorine", 0.64),
    ]
    scene["bodies"] = []
    for rank, ((key, label, weight), centre) in enumerate(zip(models, [(0, 0, -40), (20, 30, -60), (-30, -20, -80)], strict=True), 1):  # fmt: skip
        scene["bodies"].append(
            {
                "name": f"IP3D-0{rank}",
                "quantity": "deposit_body",
                "level": 5.0,
                "unit": "mV/V",
                "colour": [0.85, 0.3, 0.6],
                "deposit": _deposit(rank, key, label, weight, "Altan Jim"),
                "area": "Altan Jim",
                "cell_mask": cube_cells(centre, 15.0),
            }
        )
    return scene


LABEL_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try{
  draw();
  const written=[...document.querySelectorAll('#labels div')];
  const boxes=written.map(l=>l.getBoundingClientRect());
  result.overlaps=boxes.flatMap((a,i)=>boxes.map((b,j)=>j>i&&a.left<b.right&&b.left<a.right&&a.top<b.bottom&&b.top<a.bottom?[written[i].textContent,written[j].textContent]:null)).filter(Boolean);
  result.area=written.filter(l=>l.classList.contains('area')).map(l=>l.textContent);
  result.deposits=written.filter(l=>l.classList.contains('deposit')).map(l=>[l.textContent,l.title]);
  result.lines=written.filter(l=>l.classList.contains('line')).length;
  const style=getComputedStyle(written.find(l=>l.classList.contains('area')));
  result.font=[style.fontFamily,style.backgroundColor,style.borderTopStyle,style.textShadow!=='none'];
  // Close in on the area: the lines' names, too short to carry them far off, come in.
  for(let k=0;k<8;k++)camera.zoom(-200);draw();
  result.linesNear=document.querySelectorAll('#labels .line').length;
  const near=[...document.querySelectorAll('#labels div')].map(l=>l.getBoundingClientRect());
  result.overlapsNear=near.some((a,i)=>near.some((b,j)=>j>i&&a.left<b.right&&b.left<a.right&&a.top<b.bottom&&b.top<a.bottom));
  document.querySelector('[data-language="mn"]').click();draw();
  result.mongolian=[...document.querySelectorAll('#labels .deposit')].map(l=>l.textContent);
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='label-result';out.textContent=JSON.stringify(result);document.body.append(out);
},200));
"""


def test_the_opening_labels_never_overlap_and_name_bodies_briefly(tmp_path):
    browser = require_browser("the scene's labels")
    page = before_first_draw(render_scene_html(_crowded_scene()), LABEL_CHECKS)
    result = browser_result(
        browser, tmp_path, page, "label-result", window="1200,800", budget_ms=5000
    )
    assert "error" not in result, result
    assert result["overlaps"] == [], result
    assert result["area"] == ["Altan Jim"]
    full = "#1 IP3D-01 · Polymetallic Ag-Pb-Zn(-Cu) vein or replacement · weight 0.37"
    # Its rank, its leading model's short name and that model's weighted support ratio against
    # barren ground; its hover gives its full name, then what its model means by the glossary (the
    # body has no band of evidence to explain).
    vein = glossary.load()["polymetallic_vein"]
    hover = f"{full}\n\n{vein.term.en}: {vein.what.en}"
    assert ["#1 Polymetallic vein · SR 30", hover] in result["deposits"], result
    assert all(text.startswith("#") and len(text) < 30 for text, _ in result["deposits"])
    family, background, border, halo = result["font"]
    assert "monospace" not in family.casefold() and "consolas" not in family.casefold()
    assert background == "rgba(0, 0, 0, 0)" and border == "none" and halo
    # Far off the twenty lines are too short to carry their names; close in some come in, and
    # still none overlaps another.
    assert result["lines"] == 0 and result["linesNear"] > 0 and not result["overlapsNear"], result
    assert "#1 Олон металлын судал · SR 30" in result["mongolian"], result


#: Once the page has loaded: every deposit body's label and how it looks, the labels that overlap,
#: the lines leading moved names back, and the lines the snapshot strokes.
CROWD_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try{
  draw();
  // Every body is named at opening; Label every anomaly body off leaves the names of those that
  // glow, and on again names them all.
  result.opening=document.querySelectorAll('#labels .deposit').length;
  const everything=document.getElementById('label-all');everything.checked=false;everything.dispatchEvent(new Event('change'));draw();
  result.thinned=document.querySelectorAll('#labels .deposit').length;
  everything.checked=true;everything.dispatchEvent(new Event('change'));draw();
  const written=[...document.querySelectorAll('#labels div')],deposits=written.filter(l=>l.classList.contains('deposit'));
  const boxes=written.map(l=>l.getBoundingClientRect());
  result.overlaps=boxes.flatMap((a,i)=>boxes.map((b,j)=>j>i&&a.left<b.right&&b.left<a.right&&a.top<b.bottom&&b.top<a.bottom?[written[i].textContent,written[j].textContent]:null)).filter(Boolean);
  result.deposits=deposits.length;
  result.looks=[...new Set(deposits.map(l=>{const s=getComputedStyle(l);return [s.fontSize,s.fontWeight,s.color,s.opacity].join(' ');}))];
  result.leaders=[document.querySelectorAll('#labels svg.leaders path:not(.under)').length,document.querySelectorAll('#labels svg.leaders circle').length];
  const lines=[];const lineTo=CanvasRenderingContext2D.prototype.lineTo;
  CanvasRenderingContext2D.prototype.lineTo=function(...args){lines.push(args);return lineTo.apply(this,args);};
  HTMLAnchorElement.prototype.click=function(){result.snapshotLines=lines.length;finish();};
  document.getElementById('tool-snapshot').click();
 }catch(e){result.error=String(e&&e.stack||e);finish();}
 function finish(){if(document.getElementById('crowd-result'))return;const out=document.createElement('pre');out.id='crowd-result';out.textContent=JSON.stringify(result);document.body.append(out);}
},200));
"""


def test_every_body_is_named_in_one_style_each_readable_with_a_line_back_where_it_moved(tmp_path):
    """Twenty-four deposit bodies within a few metres of one another, eight of them ranked barren
    ground first and glowing not at all: every body is named at opening (the owner's decision of
    14 December 2026), those eight unnamed with Label every anomaly body off (the owner's request
    of 9 December 2026), each name in the same size, weight, colour and opacity, none over
    another, the names moved from their bodies led back by a line ending in a dot at the body,
    and the snapshot draws those lines as well."""

    browser = require_browser("a crowd of deposit bodies' names")
    scene = _crowded_scene()
    scene["overlays"] = scene["overlays"][:1]
    body = scene["bodies"][0]
    scene["bodies"] = []
    for k in range(24):
        deposit = _deposit(k + 1, "polymetallic_vein", "Polymetallic Ag-Pb-Zn(-Cu) vein or replacement", 0.3, "Altan Jim")  # fmt: skip
        if k % 3 == 2:
            deposit.update(barren_first=True, evidence="barren", glow="none")
        centre = (8 * (k % 6) - 20, 8 * (k // 6) - 12, -40)
        scene["bodies"].append({**body, "name": f"IP3D-{k + 1:02d}", "deposit": deposit, "cell_mask": cube_cells(centre, 3.0, 2.0)})  # fmt: skip
    page = before_first_draw(render_scene_html(scene), CROWD_CHECKS)
    result = browser_result(
        browser, tmp_path, page, "crowd-result", window="1200,800", budget_ms=5000
    )
    assert "error" not in result, result
    assert result["opening"] == 24 and result["thinned"] == 16, result
    assert result["deposits"] == 24 and len(result["looks"]) == 1, result
    assert result["overlaps"] == [], result
    paths, dots = result["leaders"]
    assert paths == dots and paths > 0, result
    assert result["snapshotLines"] >= 2 * paths, result


TICK_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try{
  draw();
  const ticks=[...document.querySelectorAll('#labels .tick')];
  const rl=ticks.filter(t=>t.textContent.includes('RL'));
  const boxes=ticks.map(t=>t.getBoundingClientRect());
  result.rl=rl.map(t=>t.textContent);result.all=rlTicks.length;
  result.overlap=boxes.some((a,i)=>boxes.some((b,j)=>j>i&&a.left<b.right&&b.left<a.right&&a.top<b.bottom&&b.top<a.bottom));
  result.floor=rl.filter(t=>t.classList.contains('floor')).map(t=>t.textContent);
  result.floating=document.querySelectorAll('#labels .ground,#labels .floor:not(.tick)').length;
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='tick-result';out.textContent=JSON.stringify(result);document.body.append(out);
},200));
"""


def test_the_rl_post_keeps_round_ticks_that_clear_each_other_and_names_the_floor(tmp_path):
    """A model 2 km deep under a 6 km licence: the post's ticks every 200 m would pile up at its
    corner, so it keeps every n-th from the floor up, the lowest naming the floor, and no tick
    overlaps another; the ground and floor no longer float labels of their own over the scene."""

    browser = require_browser("the axis ticks")
    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    scene["bounds"].update(emin=-3000, emax=3000, nmin=-3000, nmax=3000, zmin=-2000, zmax=100)
    scene["view_span_m"] = 6000
    scene["boundary"] = [
        [[-3000, -3000], [3000, -3000], [3000, 3000], [-3000, 3000], [-3000, -3000]]
    ]
    page = before_first_draw(render_scene_html(scene), TICK_CHECKS)
    result = browser_result(
        browser, tmp_path, page, "tick-result", window="1000,700", budget_ms=4000
    )
    assert "error" not in result, result
    assert result["overlap"] is False, result
    assert 2 <= len(result["rl"]) < result["all"], result
    assert result["floor"] == ["Floor RL -2000"], result
    assert result["floating"] == 0


def _hole(hole_id: str, kind: str, e: float, n: float) -> dict:
    return {"id": hole_id, "label": hole_id, "kind": kind, "e": e, "n": n, "z": 0.0, "e1": e, "n1": n, "z1": -150.0, "depth_m": 150.0}  # fmt: skip


def _drilled_scene():
    """Historical and 2026 holes, a trench outline (as a drill run's programme trench is drawn)
    and an IP line as long as it, seen whole across a 2 km licence."""

    scene = _scene()
    scene["geology"], scene["bodies"] = [], []
    scene["bounds"].update(emin=-1000, emax=1000, nmin=-1000, nmax=1000, zmin=-200, zmax=20)
    scene["view_span_m"] = 2000
    scene["drillholes"] = [
        _hole("DH-3694-26", "historical", -400.0, 300.0),
        _hole("DTDH2601", "current", 400.0, -300.0),
    ]
    trenches = {
        "name": "Proposed trenches",
        "label_role": "trench",
        "classes": [{"key": "trench", "colour": [0.75, 0.45, 0.1], "label": "trench", "count": 1}],
        "rings": [{"pts": [[300, 300], [340, 300]], "cls": "trench", "label": "K-9"}],
    }
    line = {"pts": [[-340, -300], [-300, -300]], "cls": "line", "label": "L-7"}
    scene["overlays"] = [
        trenches,
        {
            "name": "IP lines",
            "label_role": "line",
            "classes": [
                {"key": "line", "colour": [0.9, 0.5, 0.2], "label": "DC/IP line", "count": 1}
            ],
            "rings": [line],
        },  # fmt: skip
    ]
    return scene


DRILLED_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try{
  draw();
  const names=cls=>[...document.querySelectorAll('#labels .'+cls)].map(l=>l.textContent);
  const tick=document.getElementById('hlab');
  result.ticked=tick.checked;result.holes=names('hole');result.lines=names('line');
  tick.click();draw();result.unticked=names('hole');
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='drilled-result';out.textContent=JSON.stringify(result);document.body.append(out);
},200));
"""


def test_every_hole_and_trench_is_named_when_the_view_opens(tmp_path):
    """Historical holes are named from the start, as the holes of 2026 are, and unticking Label
    historical holes takes their names away; a trench outline is named at its first point
    however small it is drawn, while an IP line as short waits until the camera nears it."""

    browser = require_browser("the names of holes and trenches")
    page = before_first_draw(render_scene_html(_drilled_scene()), DRILLED_CHECKS)
    result = browser_result(
        browser, tmp_path, page, "drilled-result", window="1200,800", budget_ms=5000
    )
    assert "error" not in result, result
    assert result["ticked"] is True
    assert sorted(result["holes"]) == ["DH-3694-26", "DTDH2601"]
    assert result["lines"] == ["K-9"]
    assert result["unticked"] == ["DTDH2601"]
