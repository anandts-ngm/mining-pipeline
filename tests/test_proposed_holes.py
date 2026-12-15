"""The holes finished drill calculations designed, drawn in the licence's 3-D view: read as the
drill package selects them, classed and ranked by a hole-value run, and drawn apart from the
drilled holes."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import box

from tests.helpers.proposed import (
    COLLAR_SLOPE_DEG,
    ROUTE_M,
    SITE_RECORD,
    drill_run,
    empty_drill_run,
    hole_value_run,
    with_body_hole,
    without_access,
)

EPSG = 32649
E0, N0 = 500_000.0, 4_500_000.0
AREAS = [("West", box(E0 - 500, N0 - 500, E0 + 30, N0 + 500)), ("East", box(E0 + 30, N0 - 500, E0 + 500, N0 + 500))]  # fmt: skip


def _holes(tmp_path, values=None, *, more=()):
    from mining_pipeline.products.proposed_holes import proposed_holes

    drill = drill_run(tmp_path / "drill", E0, N0, epsg=EPSG)
    valued = [hole_value_run(tmp_path / "value", drill, values)] if values is not None else []
    return proposed_holes([drill, *more], valued, epsg=EPSG, areas=AREAS)


def test_a_drill_runs_holes_are_read_as_its_package_draws_them(tmp_path):
    holes, runs = _holes(tmp_path)
    # The programme in its order, then the Pareto-optimal options by their median utility; the
    # option off the Pareto front is not drawn.
    assert [hole["id"] for hole in holes] == ["TH-01", "TH-02", "TV01-0004", "TV01-0003"]
    assert [hole["proposal"]["rank"] for hole in holes] == [1, 2, 3, 4]
    assert [hole["proposal"]["best"] for hole in holes] == [True, False, False, False]
    assert {hole["proposal"]["hole_class"] for hole in holes} == {None}
    assert {hole["proposal"]["rank_basis"] for hole in holes} == {"programme"}
    assert [hole["label"] for hole in holes][:2] == ["TH-01 · #1", "TH-02 · #2"]
    assert [hole["area"] for hole in holes] == ["West", "East", "East", "West"]
    # Each records the colour its drill package draws it in (color_ramps.proposed_hole_colour):
    # the run's first hole lime, the second orange, an option deep sky blue.
    colours = [hole["proposal"]["package_colour"] for hole in holes]
    assert colours == ["#00ff00", "#ffa500", "#00bfff", "#00bfff"]
    assert runs == [
        {
            "run": "drill",
            "value_run": None,
            "designed": ["TH-01", "TH-02", "TV01-0004", "TV01-0003"],
            "drawn": ["TH-01", "TH-02", "TV01-0004", "TV01-0003"],
            "not_worth_drilling": [],
            "note": None,
        }
    ]
    first = holes[0]
    assert first["kind"] == "proposed"
    # On its straight planned path from the run's collar: 200 m at -60 towards grid east.
    assert (first["e"], first["n"], first["z"]) == (E0, N0, 1000.0)
    assert first["e1"] == pytest.approx(E0 + 100.0)
    assert first["z1"] == pytest.approx(1000.0 - 200.0 * math.sin(math.radians(60.0)))
    # A straight planned path from collar to toe: no survey is claimed.
    assert "surveys" not in first
    assert first["path_basis"].startswith("planned straight path")
    intervals = {(row["kind"], row["from_m"]): row for row in first["proposal"]["intervals"]}
    zone = intervals[("target zone", 40.0)]
    assert zone["to_m"] == 90.0
    assert zone["vertical_from_m"] == pytest.approx(34.6, abs=0.05)
    assert zone["vertical_to_m"] == pytest.approx(77.9, abs=0.05)
    assert zone["minerals"] == ["chalcopyrite (Cu)", "molybdenite (Mo)"]
    assert (zone["entry_m"], zone["exit_m"]) == ([30.0, 40.0, 55.0], [75.0, 90.0, 100.0])
    assert zone["hit_fraction"] == 0.5
    # The predicted log's target ground (at least half the realisations) and its rock, and the
    # run's grade interval.
    ground = intervals[("target ground", 40.0)]
    assert (ground["to_m"], ground["share"]) == (80.0, [0.6, 0.7])
    rocks = [row for row in first["proposal"]["intervals"] if row["kind"] == "rock"]
    assert [(row["rock"], row["from_m"], row["to_m"]) for row in rocks] == [
        ("volcanic", 20.0, 60.0),
        ("granite", 60.0, 100.0),
    ]
    grade = intervals[("grade", 50.0)]
    assert (
        grade["element"],
        grade["expected_share"],
        grade["probability_min"],
        grade["expected_grade"],
    ) == ("Cu", 0.35, 0.3, 0.08)
    # An option has no predicted log: its target zone alone.
    assert {row["kind"] for row in holes[3]["proposal"]["intervals"]} == {"target zone"}


def test_a_hole_value_run_leaves_out_the_holes_not_worth_drilling_and_ranks_the_rest(tmp_path):
    holes, runs = _holes(
        tmp_path,
        {
            "TV01-0001": ("exploration", 3),
            "TV01-0002": ("not worth drilling", 4),
            "TV01-0003": ("resource", 1),
            "TV01-0004": ("exploration", 2),
            "TV01-0005": ("resource", 5),
        },
    )
    # Ranked by the hole-value run; the option off the Pareto front stays out, as in the package.
    assert [hole["id"] for hole in holes] == ["TV01-0003", "TV01-0004", "TH-01"]
    assert [hole["proposal"]["hole_class"] for hole in holes] == [
        "resource",
        "exploration",
        "exploration",
    ]
    assert [hole["proposal"]["rank"] for hole in holes] == [1, 2, 3]
    assert holes[0]["proposal"]["best"] and holes[0]["proposal"]["rank_basis"] == "value"
    assert holes[2]["proposal"]["hole_value_rank"] == 3
    assert holes[2]["proposal"]["candidates"] == 5
    assert holes[2]["proposal"]["value_of_information_usd"] == pytest.approx(1e6 / 3)
    assert holes[2]["proposal"]["value_of_information_se_usd"] == 20_000.0
    assert holes[2]["proposal"]["hole_cost_usd"] == 55_000.0
    assert holes[2]["proposal"]["value_run"] == "value"
    assert runs[0]["not_worth_drilling"] == ["TH-02"]
    # Each drawn hole's value is of the one test area, and the view says such values are
    # alternatives.
    from mining_pipeline.products.proposed_holes import PROPOSED_NOTE

    assert {hole["proposal"]["information_target"] for hole in holes} == {"Test area"}
    assert "the values of holes about the same target are alternatives, not a sum" in PROPOSED_NOTE


def test_the_best_hole_is_the_first_of_each_drill_calculation_and_the_view_says_so(tmp_path):
    from mining_pipeline.products.proposed_holes import PROPOSED_NOTE, proposed_holes

    # Two runs collared in one area each rank their own designs, so each has a best hole there;
    # the first run's holes lie in two areas and still have one best hole between them.
    first = drill_run(tmp_path / "drill", E0, N0, epsg=EPSG)
    second = drill_run(tmp_path / "second", E0 - 100.0, N0, epsg=EPSG, prefix="SH")
    holes, _ = proposed_holes([first, second], epsg=EPSG, areas=AREAS)
    best = [hole for hole in holes if hole["proposal"]["best"]]
    assert [(hole["id"], hole["proposal"]["drill_run"], hole["area"]) for hole in best] == [
        ("TH-01", "drill", "West"),
        ("SH-01", "second", "West"),
    ]
    assert {hole["area"] for hole in holes if hole["proposal"]["drill_run"] == "drill"} == {
        "West",
        "East",
    }
    assert "The best-ranked hole of each drill calculation is drawn wider." in PROPOSED_NOTE
    assert "of each area" not in PROPOSED_NOTE


def test_a_drill_programme_is_listed_under_its_area_wherever_its_collars_lie(tmp_path):
    """Every hole of a drill calculation is listed under the area the calculation is about,
    though a collar lies outside that area's outline: the area its deposit-type link aims at,
    else the area its deposit-body tier reads (a link aimed at one body); a run about an area the
    view does not have lists each hole under the area holding its collar (the consistency audit
    of 7 December 2026, F03)."""

    from mining_pipeline.core.drilling.design_records import programme_area
    from mining_pipeline.products.proposed_holes import proposed_holes

    def record(folder: Path, name: str, content: dict) -> None:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(json.dumps(content), encoding="utf-8")

    linked = drill_run(tmp_path / "linked", E0, N0, epsg=EPSG)
    record(linked, "05_targets/Target_Summary.json",
           {"deposit_types": {"hypotheses_run": "h", "target": {"kind": "area", "name": "east"}}})  # fmt: skip
    body = drill_run(tmp_path / "body", E0, N0, epsg=EPSG, prefix="BH")
    record(body, "05_targets/Target_Summary.json",
           {"deposit_types": {"hypotheses_run": "h", "target": {"kind": "body", "name": "h IP3D-01"}}})  # fmt: skip
    record(body, "Targeting_Run.json", {"hole_tiers": {"deposit_bodies": {"area": "West"}}})
    elsewhere = drill_run(tmp_path / "elsewhere", E0, N0, epsg=EPSG, prefix="EH")
    record(elsewhere, "Targeting_Run.json", {"hole_tiers": {"deposit_bodies": {"area": "North"}}})
    unnamed = drill_run(tmp_path / "unnamed", E0, N0, epsg=EPSG, prefix="UH")
    assert [programme_area(run) for run in (linked, body, elsewhere, unnamed)] == [
        "east", "West", "North", None
    ]  # fmt: skip
    holes, _ = proposed_holes([linked, body, elsewhere, unnamed], epsg=EPSG, areas=AREAS)
    listed: dict[str, list] = {}
    for hole in holes:
        listed.setdefault(hole["proposal"]["drill_run"], []).append(hole["area"])
    by_collar = ["West", "East", "East", "West"]
    assert listed == {
        "linked": ["East"] * 4, "body": ["West"] * 4, "elsewhere": by_collar, "unnamed": by_collar
    }  # fmt: skip


def test_a_run_with_nothing_to_draw_says_so_and_the_view_still_draws(tmp_path):
    empty = empty_drill_run(tmp_path / "empty", epsg=EPSG)
    holes, runs = _holes(tmp_path, {"TV01-0001": ("not worth drilling", 1)}, more=[empty])
    assert holes == []
    assert [(run["run"], run["note"]) for run in runs] == [
        ("drill", "no designed hole is a resource or exploration hole by value"),
        ("empty", "designed no hole"),
    ]


def test_a_hole_no_vehicle_reaches_carries_its_asterisk_flag_and_footnote_in_the_view(tmp_path):
    """The owner's decision of 8 December 2026: the view labels a hole kept though no site met
    the collar slope limit or the vehicle reach with an asterisk after its id, and its details
    carry its flag and the footnote its run's record words; its id stays as recorded."""

    from mining_pipeline.core.drilling.collar_sites import site_footnote
    from mining_pipeline.products.proposed_holes import proposed_holes

    drill = without_access(drill_run(tmp_path / "drill", E0, N0, epsg=EPSG))
    holes, _ = proposed_holes([drill], [], epsg=EPSG, areas=AREAS)
    first, second = holes[:2]
    assert (first["id"], first["label"]) == ("TH-01", "TH-01* · #1")
    assert first["proposal"]["site_flag"] == "unreachable"
    assert first["proposal"]["site_note"] == site_footnote(SITE_RECORD)
    assert (second["label"], second["proposal"]["site_flag"]) == ("TH-02 · #2", None)
    assert second["proposal"]["site_note"] is None
    # Each hole's details give the slope its collar stands on and, where a vehicle reaches it,
    # the route's length.
    assert [hole["proposal"]["terrain_slope_deg"] for hole in (first, second)] == [
        COLLAR_SLOPE_DEG
    ] * 2
    assert [hole["proposal"]["route_length_m"] for hole in (first, second)] == [None, ROUTE_M]


def test_a_barren_first_hole_kept_beyond_its_limits_carries_both_flags_in_the_view(tmp_path):
    """The owner's decisions of 8 December 2026: a deposit-body hole through a body whose run
    ranks barren ground first, kept though it breaks a limit of the hole, is starred, its
    details carry its flag and the footnote worded for a hole kept beyond the search's limits,
    and its body the flag that barren ground is still ranked first."""

    import pandas as pd

    from mining_pipeline.core.drilling.body_holes import BARREN_FIRST_HOLE
    from mining_pipeline.core.drilling.collar_sites import site_footnote
    from mining_pipeline.products.proposed_holes import proposed_holes

    drill = with_body_hole(drill_run(tmp_path / "drill", E0, N0, epsg=EPSG), E0 + 300.0, N0)
    designs = drill / "06_designs"
    programme = pd.read_csv(designs / "Drill_Programme.csv")
    body = programme.drill_hole_id == "TH-DB01"
    programme["site_flag"] = None
    programme["body_flag"] = None
    programme.loc[body, "site_flag"] = "longer than the 300 m maximum; within 50 m of TH-01"
    programme.loc[body, ["body_band", "body_flag"]] = ["barren", BARREN_FIRST_HOLE]
    programme.to_csv(designs / "Drill_Programme.csv", index=False)
    record = {**SITE_RECORD, "maximum_length_m": 300.0, "minimum_separation_m": 50.0}
    path = designs / "Designs_Summary.json"
    summary = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    path.write_text(json.dumps({**summary, "collar_sites": record}), encoding="utf-8")
    holes, _ = proposed_holes([drill], [], epsg=EPSG, areas=AREAS)
    kept = next(hole for hole in holes if hole["id"] == "TH-DB01")
    assert kept["label"].startswith("TH-DB01* · #")
    proposal = kept["proposal"]
    assert proposal["site_flag"] == "longer than the 300 m maximum; within 50 m of TH-01"
    assert proposal["site_note"] == site_footnote(record, beyond=True)
    assert proposal["deposit_body"]["flag"] == BARREN_FIRST_HOLE
    assert proposal["deposit_body"]["band"] == "barren"
    others = [hole for hole in holes if hole["id"] != "TH-DB01"]
    assert all(hole["proposal"]["site_note"] is None for hole in others)


def test_hole_values_of_another_run_or_twice_over_are_refused(tmp_path):
    from mining_pipeline.products.proposed_holes import proposed_holes

    drill = drill_run(tmp_path / "drill", E0, N0, epsg=EPSG)
    other = drill_run(tmp_path / "other", E0, N0, epsg=EPSG)
    stray = hole_value_run(tmp_path / "stray", other, {"TV01-0001": ("exploration", 1)})
    with pytest.raises(ValueError, match="not given"):
        proposed_holes([drill], [stray], epsg=EPSG)
    twice = [
        hole_value_run(tmp_path / name, drill, {"TV01-0001": ("exploration", 1)})
        for name in ("first", "second")
    ]
    with pytest.raises(ValueError, match="both value the holes of drill"):
        proposed_holes([drill], twice, epsg=EPSG)
    with pytest.raises(ValueError, match="EPSG"):
        proposed_holes([drill], [], epsg=32647)


def test_the_view_binds_drill_and_hole_value_runs_as_run_folders():
    from mining_pipeline.engine.workflows.adapters.interpretation_scene import OPERATION

    for key in ("drill_runs", "hole_value_runs"):
        assert key in OPERATION.input_keys
        assert key in OPERATION.run_folder_inputs


def test_the_planned_hole_colour_is_far_from_the_traces_and_every_data_palette():
    """The one planned colour, which the native viewers draw every proposed hole in and a 3-D
    view a hole its scene records no drill-package colour for, whatever its class, lies far
    (CIEDE2000) from the drilled traces' magenta and sage and from the trench brown, and from the
    palettes the view draws data in, the terrain and the geology units. The drill packages'
    colours, which the view draws every other proposed hole in, are held to the drawing
    standard in tests/test_scene_drawing_standard.py."""

    import matplotlib
    from skimage.color import deltaE_ciede2000, rgb2lab

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.drill_style import drillhole_style

    def lab(colours):
        return rgb2lab(np.asarray(colours, float).reshape(-1, 1, 3)).reshape(-1, 3)

    def nearest(colour, colours):
        return float(
            deltaE_ciede2000(np.repeat(lab([colour]), len(colours), 0), lab(colours)).min()
        )

    def ramp(key):
        return [color_ramps.sample(key, t) for t in np.linspace(0, 1, 65)]

    geology = [
        matplotlib.colormaps[name](i)[:3]
        for name in color_ramps.GEOLOGY_PALETTES
        for i in range(matplotlib.colormaps[name].N)
    ]
    terrain = [matplotlib.colormaps["terrain"](0.25 + 0.75 * t)[:3] for t in np.linspace(0, 1, 65)]
    colour = color_ramps.hex_to_rgb(color_ramps.PROPOSED_HOLE_COLOUR)
    assert nearest(colour, [color_ramps.hex_to_rgb(color_ramps.DRILL_TRACE_COLOUR)]) > 50
    assert nearest(colour, [color_ramps.hex_to_rgb(color_ramps.HISTORICAL_HOLE_COLOUR)]) > 25
    assert nearest(colour, [color_ramps.hex_to_rgb(color_ramps.TRENCH_COLOUR)]) > 50
    for palette in (
        "resistivity", "chargeability", "susceptibility", "magnetic_field",
        "signed_geophysics", "geochemistry", "magnitude", "hillshade",
    ):  # fmt: skip
        assert nearest(colour, ramp(palette)) > 15, palette
    assert nearest(colour, terrain) > 15
    assert nearest(colour, geology) > 15
    style = drillhole_style({})
    assert style["planned_color"] == list(colour)
    assert not {"proposed_colors", "proposed_dash_m", "proposed_gap_m"} & style.keys()
    assert style["proposed_best_radius_m"] > style["radius_m"]
    assert style["proposed_target_radius_m"] > style["proposed_best_radius_m"]


def test_the_package_reads_its_designs_through_the_shared_readers(tmp_path):
    from mining_pipeline.core.drilling.design_records import design_tables, drawn_rows

    drill = drill_run(tmp_path / "drill", E0, N0, epsg=EPSG)
    tables = design_tables(drill / "06_designs")
    assert [
        (row["design_id"], programme)
        for row, programme in drawn_rows(tables.programme, tables.pareto)
    ] == [  # fmt: skip
        ("TV01-0001", True),
        ("TV01-0002", True),
        ("TV01-0004", False),
        ("TV01-0003", False),
    ]
    assert len(tables.logs) == 5 and len(tables.grade_intervals) == 1
    empty = design_tables(empty_drill_run(tmp_path / "empty", epsg=EPSG) / "06_designs")
    assert empty.programme.empty and empty.pareto.empty
    assert json.loads((drill / "Operation_Native_Spec.json").read_text())["epsg"] == EPSG


PROPOSED_CHECKS = r"""
setTimeout(()=>{
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 const same=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
 try{
  SceneI18n.set('en');showGround=showFloor=false;draw();
  const symbols=three.holeSymbols(),of=kind=>symbols.filter(s=>holes[s.hole].kind===kind);
  const drilled=of('current').concat(of('historical'));
  check(drilled.length===1&&same(drilled[0].pieces[0].colour,[1,0,1]),'the current drilled hole stays neon magenta');
  const proposed=holes.filter(o=>o.kind==='proposed'&&o.path),planned=of('proposed'),pieces=planned.flatMap(s=>s.pieces);
  check(new Set(proposed.map(o=>o.h.proposal.hole_class)).size===2,'the holes drawn are of both classes');
  // Each is drawn in the colour its drill package draws it in, whatever its class: the run's
  // first programme hole lime, an option deep sky blue; one whose scene records no package
  // colour in the planned aquamarine.
  const rgb=c=>c.map(v=>Math.round(v*255)),packaged=s=>SceneInspection.hexColour(holes[s.hole].h.proposal.package_colour);
  check(planned.length===3&&planned.every(s=>packaged(s)&&s.pieces.every(t=>same(t.colour,packaged(s)))),'every proposed hole, resource or exploration, takes its drill package colour, its sleeve too');
  // Its line and each sleeve are cased: drawn over a casing proposed_casing_px wide on each side
  // in the trace's dark rim colour; a drilled hole has none.
  check(planned.every(s=>s.pieces.every(t=>t.casing===drillStyle.proposed_casing_px&&same(t.casingColour,drillStyle.trace_halo_color))),'each proposed line and sleeve is cased in the dark rim colour');
  check(drilled.every(s=>s.pieces.every(t=>!t.casing)),'a drilled hole has no casing');
  check(same(planned.map(s=>rgb(s.pieces[0].colour)).sort(),[[0,191,255],[0,191,255],[0,255,0]]),'the first programme hole is lime and each option deep sky blue: '+JSON.stringify(planned.map(s=>rgb(s.pieces[0].colour))));
  check(same(rgb(SceneInspection.proposedColour({},drillStyle.planned_color)),[0,255,234]),'a hole whose scene records no package colour takes the planned aquamarine');
  // Each is one line along its whole planned path, a stretch for each step of the path that
  // moves, so it is continuous, not dashes; the best hole two pixels wider, a target interval's
  // sleeve four.
  const steps=o=>o.path.slice(1).filter((p,k)=>Math.hypot(p[0]-o.path[k][0],p[1]-o.path[k][1],p[2]-o.path[k][2])>=1e-9).length;
  const trace=o=>symbols.find(s=>holes[s.hole]===o).pieces[0];
  check(proposed.filter(o=>!o.h.proposal.best).every(o=>trace(o).width===drillStyle.trace_minimum_px&&trace(o).stretches===steps(o)),'each proposed hole is a continuous line along its planned path');
  check(proposed.filter(o=>o.h.proposal.best).every(o=>trace(o).width===drillStyle.trace_minimum_px+2&&trace(o).stretches===steps(o)),'the best hole of its drill calculation is drawn wider, as a continuous line');
  check(pieces.some(t=>t.width===drillStyle.trace_minimum_px+4),'each predicted target interval is a wider sleeve');
  check(pieces.every(t=>!same(t.colour,[1,0,1])),'no proposed hole is drawn in the trace colour');
  const first=document.querySelector('#hud details.layer-group');
  check(first&&first.id==='layers-proposed'&&!first.open,'the proposed holes head the layer tree, closed as every group opens');
  check(first.textContent.includes('Proposed drill holes')&&first.textContent.includes('Resource hole')&&first.textContent.includes('#1'),'the group lists each hole with its rank and class: '+first.textContent);
  check(first.querySelectorAll('.proposed-hole .sw').length===proposed.length,'each hole row keeps its swatch');
  const best=holes.findIndex(o=>o.h.proposal&&o.h.proposal.best);
  check(document.querySelector('#labels .hole.proposed.best').textContent.includes('TH-01 · #1'),'the best hole is labelled with its id and rank');
  // The best hole is named first; the designs collared beside it stand beside it or give way,
  // so no two names overlap.
  const proposedLabels=[...document.querySelectorAll('#labels .hole.proposed')];
  check(proposedLabels.length>=1&&proposedLabels[0].classList.contains('best'),'the best hole is named before the other designs');
  const boxes=proposedLabels.map(l=>l.getBoundingClientRect());
  check(boxes.every((a,i)=>boxes.every((b,j)=>j<=i||a.right<=b.left||b.right<=a.left||a.bottom<=b.top||b.bottom<=a.top)),'no two hole names overlap');
  const legend=document.getElementById('legend-layers').textContent;
  check(legend.includes('Proposed drill holes')&&legend.includes("Planned, not drilled, each in the colour its drill package draws it in, by its place in its drill calculation's programme:")&&legend.includes('Programme hole 1')&&legend.includes('Pareto-optimal option')&&legend.includes('Resource hole (1)')&&legend.includes('Exploration hole (2)')&&legend.includes('Line: the planned path. Sleeve: the predicted target interval')&&legend.includes('Wider: the best-ranked hole of each drill calculation.'),'the legend names each colour shown by the places it stands for, counts the classes and explains the drawing: '+legend);
  const entry=[...document.querySelectorAll('#legend-layers .entry')].find(e=>e.textContent.includes('Proposed drill holes'));
  check(entry.querySelectorAll('.sw').length===2,'the proposed holes have a swatch in the legend for each colour shown');
  const rows=[...document.querySelectorAll('#hud .proposed-hole')];
  check(rows.length===proposed.length&&rows.every(row=>{const i=+row.querySelector('[data-inspect]').dataset.inspect.split(':')[1];return row.querySelector('.sw').style.background===`rgb(${rgb(packaged({hole:i})).join(', ')})`;}),'each hole row\'s swatch is its own colour');
  check(!legend.includes('Dashed'),'nothing in the legend is dashed');
  // Picked on its path, half way down.
  const o=holes[best],a=o.path[0],b=o.path[o.path.length-1],at=project((a[0]+b[0])/2,(a[1]+b[1])/2,(a[2]+b[2])/2);
  check(inspector.pick(at.x,at.y)?.key==='hole:'+best,'a proposed hole is picked on its path');
  inspector.inspect('hole:'+best);
  const text=document.getElementById('feature-inspector').textContent;
  for(const word of ['Proposed drill hole','1 of 3, by the value of its information less its cost','Resource hole','USD 1,000,000 ± USD 20,000 (standard error)','USD 55,000','USD 945,000','0.50 on the planned path; 0.45 over its deviated paths','Predicted intervals','Target zone','40–90 m','34.6–77.9 m','chalcopyrite (Cu)','Target ground','Predicted rock','volcanic','Cu > 0.1 %: expected share 0.35 of the length, least likely bin 0.30; expected 0.08 %','1 of 3 candidates'])check(text.includes(word),'the details name '+word+': '+text);
  // Each area's proposed holes switch on and off together.
  const west=document.querySelector('input[data-proposed="West"]');west.click();
  check(!document.querySelector('#labels .hole.proposed.best'),'the West holes hide');
  check(holes.every((h,i)=>h.kind!=='proposed'||(layerArea(h.h)==='West')!==holeAreaShown(i)),'only the West holes hide');
  west.click();check(document.querySelector('#labels .hole.proposed.best'),'and show again');
  check(canvas.getContext('webgl2').getError()===0,'proposed holes leave WebGL clean');result.passed=true;
 }catch(error){result.error=String(error&&error.stack||error);}
 const output=document.createElement('pre');output.id='proposed-result';output.textContent=JSON.stringify(result);document.body.append(output);
},80);
"""


def test_the_view_draws_proposed_holes_apart_from_drilled_ones_and_explains_them(tmp_path):
    """Proposed holes head the layer tree, each area's with a switch; each is drawn as a
    continuous line in the colour its drill package draws it in whatever its class (never the
    drilled traces' magenta) over a dark casing, the best of its drill calculation wider, its predicted target
    interval a wider sleeve, labelled with its id and rank, and picked on its path; the legend
    gives each colour shown with the programme places it stands for and counts the classes in
    words, and each hole's row its own colour; its details give its rank, class, value of
    information with its standard error, cost, net value, hit fractions, predicted intervals
    along the hole and below the collar, and its runs."""

    from mining_pipeline.products.proposed_holes import proposed_holes
    from mining_pipeline.products.scene_browser import render_scene_html
    from tests.helpers.browser import before_first_draw, browser_result, require_browser

    browser = require_browser("proposed drill holes in the 3-D view")
    drill = drill_run(tmp_path / "drill", E0, N0, epsg=EPSG)
    valued = hole_value_run(
        tmp_path / "value",
        drill,
        {
            "TV01-0001": ("resource", 1),
            "TV01-0003": ("exploration", 2),
            "TV01-0004": ("exploration", 3),
        },  # fmt: skip
    )
    proposed, _ = proposed_holes([drill], [valued], epsg=EPSG, areas=AREAS)
    drilled = {
        "id": "DH-1", "kind": "current", "area": "East", "e": E0 + 120.0, "n": N0 - 60.0,
        "z": 1000.0, "e1": E0 + 120.0, "n1": N0 - 60.0, "z1": 850.0, "depth_m": 150.0,
        "path_basis": "Straight display between recorded collar and toe", "logs": [],
    }  # fmt: skip
    scene = {
        "project": "Proposed holes",
        "method": "licence",
        "epsg": EPSG,
        "origin": [E0 + 30.0, N0 + 30.0, 900.0],
        "bounds": {
            "emin": E0 - 200,
            "emax": E0 + 260,
            "nmin": N0 - 200,
            "nmax": N0 + 260,
            "zmin": 750,
            "zmax": 1010,
        },  # fmt: skip
        "view_span_m": 600,
        "surface_elevation_m": 1000.0,
        "bodies": [],
        "surfaces": [],
        "overlays": [],
        "boundary": [],
        "terrain": None,
        "run_id": "scene-test",
        "status": "test",
        "focus_areas": [
            {"name": name, "bounds": list(shape.bounds), "elevation_m": 1000.0}
            for name, shape in AREAS
        ],
        "drillholes": [drilled, *proposed],
    }
    page = before_first_draw(render_scene_html(scene), PROPOSED_CHECKS)
    report = browser_result(
        browser,
        tmp_path,
        page,
        "proposed-result",
        window="1300,900",
        budget_ms=4000,
        timeout=90,
    )
    assert report == {"passed": True}, report


def test_a_run_with_contingent_plans_draws_its_programme_and_the_plans_holes(tmp_path):
    import pandas as pd

    from mining_pipeline.products.proposed_holes import proposed_holes

    drill = drill_run(tmp_path / "drill", E0, N0, epsg=EPSG)
    (designs,) = list(Path(drill).rglob("06_designs"))
    # The plan names the option off the Pareto front and none of the Pareto-optimal options.
    pd.DataFrame(
        [
            {"step": 1, "branch": "1", "hole": "TV01-0005", "unit": "utility"},
            {"step": 2, "branch": "1/R1", "hole": "stop", "unit": "utility"},
        ]
    ).to_csv(designs / "Adaptive_Programme.csv", index=False)
    values = hole_value_run(
        tmp_path / "value",
        drill,
        {
            "TV01-0001": ("exploration", 1),
            "TV01-0002": ("not worth drilling", 4),
            "TV01-0003": ("exploration", 2),
            "TV01-0004": ("exploration", 3),
            "TV01-0005": ("exploration", 5),
        },
    )
    holes, runs = proposed_holes([drill], [values], epsg=EPSG, areas=AREAS)
    # The programme holes and the plan's hole in the hole-value run's order, the programme hole
    # not worth drilling among them with its class, values and rank; the Pareto-optimal options
    # no plan names are left to the package's tables.
    assert [hole["id"] for hole in holes] == ["TH-01", "TH-02", "TV01-0005"]
    not_worth = holes[1]["proposal"]
    assert not_worth["hole_class"] == "not worth drilling" and not_worth["hole_value_rank"] == 4
    assert not_worth["value_of_information_usd"] == pytest.approx(250_000.0)
    assert runs[0]["not_worth_drilling"] == []


def test_a_best_exploration_hole_is_drawn_with_its_tier_whatever_its_class(tmp_path):
    import pandas as pd

    from mining_pipeline.products.proposed_holes import proposed_holes

    drill = drill_run(tmp_path / "drill", E0, N0, epsg=EPSG)
    designs = drill / "06_designs"
    programme = pd.read_csv(designs / "Drill_Programme.csv")
    programme.assign(tier="best exploration").to_csv(designs / "Drill_Programme.csv", index=False)
    valued = hole_value_run(
        tmp_path / "value", drill,
        {"TV01-0001": ("not worth drilling", 1), "TV01-0002": ("not worth drilling", 2)},
    )  # fmt: skip
    holes, runs = proposed_holes([drill], [valued], epsg=EPSG, areas=AREAS)
    programme_holes = [hole for hole in holes if hole["proposal"]["candidate"] == "programme"]
    # The run proposes them whatever they are worth: drawn each with its tier and the class its
    # hole-value run gives it.
    assert [hole["id"] for hole in programme_holes] == ["TH-01", "TH-02"]
    assert {hole["proposal"]["tier"] for hole in programme_holes} == {"best exploration"}
    assert {hole["proposal"]["hole_class"] for hole in programme_holes} == {"not worth drilling"}
    # Its options the hole-value run does not class are left out, as ever.
    assert runs[0]["not_worth_drilling"] == ["TV01-0004", "TV01-0003"]
    # A run made before the tiers designed target holes.
    target, _ = _holes(tmp_path / "earlier")
    assert {hole["proposal"]["tier"] for hole in target} == {"target"}


def _body_holes(tmp_path):
    from mining_pipeline.products.proposed_holes import proposed_holes
    from tests.helpers.proposed import with_body_hole

    drill = with_body_hole(drill_run(tmp_path / "drill", E0, N0, epsg=EPSG), E0 - 100.0, N0)
    valued = hole_value_run(
        tmp_path / "value",
        drill,
        {"TV01-0001": ("exploration", 1), "DB01-0001": ("not worth drilling", 2)},
        high={"DB01-0001": ("exploration", 16_691_921.0)},
    )
    return proposed_holes([drill], [valued], epsg=EPSG, areas=AREAS)


def test_a_deposit_body_hole_is_drawn_with_its_tier_and_names_its_body(tmp_path):
    holes, runs = _body_holes(tmp_path)
    hole = next(hole for hole in holes if hole["id"] == "TH-DB01")
    proposal = hole["proposal"]
    # The run proposes it whatever it is worth: drawn with its tier and its body, and with what
    # its hole-value run makes of it at the base rate of record and at each base rate, as Altan
    # Jim's AJDH-DB01 is not worth drilling at the low base rate and an exploration hole worth
    # USD 16.7 M at the high (nkh-hole-value-altan-jim-tradeoff2-20261204-r1).
    assert proposal["tier"] == "deposit body" and proposal["hole_class"] == "not worth drilling"
    assert (proposal["base_rate"], proposal["hole_value_rank"], proposal["candidates"]) == (
        "low",
        2,
        2,
    )
    assert proposal["at_base_rates"] == [
        {
            "rate": "low",
            "class": "not worth drilling",
            "value_of_information_usd": 500_000.0,
            "net_value_of_information_usd": 445_000.0,
        },
        {
            "rate": "high",
            "class": "exploration",
            "value_of_information_usd": 16_691_921.0,
            "net_value_of_information_usd": 16_636_921.0,
        },
    ]
    body = proposal["deposit_body"]
    assert (body["body"], body["area"], body["rank"], body["ranked"]) == ("IP3D-01", "North", 1, 4)
    assert (body["model_label"], body["support_ratio"], body["band"]) == (
        "Cu(-Au-Mo) skarn",
        7.1,
        "positive",
    )
    assert (body["from_m"], body["to_m"], body["metres"]) == (60.0, 180.0, 120.0)
    assert body["crossing_share"] == 0.95 and body["crossed"][0]["body"] == "MAG-02"
    # Its stretch through the body is its first interval, drawn a sleeve as a target zone is; it
    # meets no target, so it has no target zone.
    first = proposal["intervals"][0]
    assert first["kind"] == "deposit body" and (first["from_m"], first["to_m"]) == (60.0, 180.0)
    assert first["body"] == "IP3D-01" and first["vertical_to_m"] == pytest.approx(
        180.0 * math.sin(math.radians(70.0)), abs=0.1
    )
    assert not any(item["kind"] == "target zone" for item in proposal["intervals"])
    assert "TH-DB01" not in runs[0]["not_worth_drilling"]
    # A hole of another tier carries no body.
    assert all(h["proposal"]["deposit_body"] is None for h in holes if h["id"] != "TH-DB01")


BODY_CHECKS = r"""
setTimeout(()=>{
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 try{
  SceneI18n.set('en');showGround=showFloor=false;draw();
  check(three.holeSymbols().some(s=>holes[s.hole].kind==='proposed'&&s.pieces.some(t=>t.width===drillStyle.trace_minimum_px+4)),'the stretch through the body is a wider sleeve');
  const group=document.getElementById('layers-proposed').textContent;
  check(group.includes('TH-DB01')&&group.includes('deposit body, not a target'),'the hole is listed with its tier: '+group);
  const legend=document.getElementById('legend-layers').textContent;
  check(legend.includes('DB: deposit-body hole, through a deposit-hypothesis body that glows; not a target'),'the legend names the tier: '+legend);
  check(legend.includes("Sleeve: the predicted target interval, or a deposit-body hole's stretch through its body"),'the legend says what the sleeve is: '+legend);
  check(legend.includes('Not worth drilling (1)')&&!legend.includes('Not classed'),'the legend counts the hole by its hole-value run\'s class: '+legend);
  inspector.inspect('hole:'+holes.findIndex(o=>o.h.id==='TH-DB01'));
  for(const details of document.querySelectorAll('#feature-inspector details'))details.open=true;
  const text=document.getElementById('feature-inspector').textContent;
  for(const word of ['Proposed drill hole: not a target','Deposit-body hole: not a target','Deposit body tested','IP3D-01','1 of 4 in its area','Cu(-Au-Mo) skarn','7.1','positive, a support ratio of 3 to 20: faint glow','60–180 m along the hole, 120 m inside','0.95','Other bodies crossed','MAG-02','Deposit body','IP3D-01: Cu(-Au-Mo) skarn, support ratio 7.1 against barren ground'])check(text.includes(word),'the details name '+word+': '+text);
  // What its hole-value run makes of it, at the base rate of record and at each base rate.
  const rows=Object.fromEntries([...document.querySelectorAll('#feature-inspector dl>dt')].map(dt=>[dt.textContent,dt.nextElementSibling.textContent]));
  check(rows.Class==='Not worth drilling'&&rows['Valued at']==='The low published base rate'&&rows.Cost==='USD 55,000','the class, cost and base rate of record: '+JSON.stringify(rows));
  const rated=[...document.querySelectorAll('#feature-inspector details')].find(d=>d.querySelector('summary').textContent==='At each base rate');
  const cells=rated?[...rated.querySelectorAll('tbody tr')].map(tr=>[...tr.children].map(td=>td.textContent)):[];
  check(JSON.stringify(cells)===JSON.stringify([['The low published base rate','Not worth drilling','USD 500,000','USD 445,000'],['The high published base rate','Exploration hole','USD 16,691,921','USD 16,636,921']]),'both base rates: '+JSON.stringify(cells));
  check(rows['Hole-value rank']==='2 of 2 candidates'&&!text.includes('Not classed'),'its rank among the candidates: '+JSON.stringify(rows));
  check(document.getElementById('about').textContent.includes('a deposit-body hole (DB) through a deposit-hypothesis body that glows'),'About says what the tier is');
  check(canvas.getContext('webgl2').getError()===0,'leaves WebGL clean');result.passed=true;
 }catch(error){result.error=String(error&&error.stack||error);}
 const output=document.createElement('pre');output.id='body-result';output.textContent=JSON.stringify(result);document.body.append(output);
},80);
"""


def test_the_view_shows_a_deposit_body_hole_distinctly_with_its_body(tmp_path):
    """The deposit-body tier in the view: its hole listed with its tier, a legend line for the
    tier by the code its ids carry, solid over its stretch through its body, details naming the
    body, its rank, model, support ratio and band, and About saying what the tier is."""

    from mining_pipeline.products.proposed_holes import PROPOSED_NOTE
    from mining_pipeline.products.scene_browser import render_scene_html
    from tests.helpers.browser import before_first_draw, browser_result, require_browser

    browser = require_browser("a deposit-body hole in the 3-D view")
    holes, _ = _body_holes(tmp_path)
    scene = {
        "project": "Deposit-body hole",
        "method": "licence",
        "epsg": EPSG,
        "origin": [E0, N0, 900.0],
        "bounds": {
            "emin": E0 - 250,
            "emax": E0 + 250,
            "nmin": N0 - 250,
            "nmax": N0 + 250,
            "zmin": 750,
            "zmax": 1010,
        },  # fmt: skip
        "view_span_m": 600,
        "surface_elevation_m": 1000.0,
        "bodies": [],
        "surfaces": [],
        "overlays": [],
        "boundary": [],
        "terrain": None,
        "run_id": "scene-test",
        "status": "test",
        "scene_notes": [PROPOSED_NOTE],
        "drillholes": [hole for hole in holes if hole["id"] == "TH-DB01"],
    }
    page = before_first_draw(render_scene_html(scene), BODY_CHECKS)
    report = browser_result(
        browser,
        tmp_path,
        page,
        "body-result",
        window="1300,900",
        budget_ms=4000,
        timeout=90,
    )
    assert report == {"passed": True}, report
