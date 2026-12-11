"""Core pXRF along the holes of a 3-D view: one fixed scale per element for every hole and
licence, the reference scale kept apart from instruments the database did not convert, and a
trace colour no data is drawn in."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib
import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core import methodology
from mining_pipeline.core.drilling.database_run import SUMMARY, read_run
from mining_pipeline.core.methodology import MethodologyError, load_element_scales
from mining_pipeline.products import color_ramps, drill_pxrf_tracks
from mining_pipeline.products.drill_style import drillhole_style

REFERENCE = "Vanta 801119"
SCALE = f"{REFERENCE} scale"


def test_every_break_follows_the_rule_from_its_cited_anchors():
    scales = load_element_scales()
    assert scales.classes == ("Background", "Weak", "Moderate", "Strong", "Very strong", "Highest")
    grade_tonnage = json.loads(
        methodology.methodology_resource_path(methodology.GRADE_TONNAGE_MODELS).read_text("utf-8")
    )
    porphyry = grade_tonnage["models"]["porphyry_cu_general_2008"]["grades"]["Cu"]["p10"]
    copper = scales.elements["Cu"]
    # Twice the upper crust's 28 ppm, up to the grade 90 % of porphyry Cu deposits exceed.
    assert copper.breaks_ppm[0] == 2 * copper.crust.ppm == 56.0
    assert copper.breaks_ppm[-1] == porphyry * 1e4 == 2400.0
    # Iron is reported as total FeO, tungsten's deposits graded as WO3: both converted to the
    # element by their molar masses.
    assert scales.elements["Fe"].crust.ppm == pytest.approx(5.04e4 * 55.845 / 71.844, rel=1e-4)
    w_upper = scales.elements["W"].upper
    assert isinstance(w_upper, methodology.DepositGrade)
    assert w_upper.element_factor == pytest.approx(183.84 / 231.84, rel=1e-4)
    for scale in scales.elements.values():
        steps = np.diff(np.log10(scale.breaks_ppm))
        # Equal factors apart, but for rounding to two significant figures.
        assert steps.max() / steps.min() < 1.3
    assert copper.class_of(55.9) == 0 and copper.class_of(56.0) == 1
    assert copper.class_of(2399.0) == 4 and copper.class_of(2400.0) == 5


def test_a_break_off_the_rule_or_an_uncited_crust_is_refused(monkeypatch):
    document = json.loads(
        methodology.methodology_resource_path(methodology.ELEMENT_SCALES).read_text("utf-8")
    )
    real = methodology.methodology_resource_bytes

    def serve(changed):
        payload = json.dumps(changed).encode()
        monkeypatch.setattr(
            methodology,
            "methodology_resource_bytes",
            lambda name: payload if name == methodology.ELEMENT_SCALES else real(name),
        )

    moved = json.loads(json.dumps(document))
    moved["elements"]["Cu"]["breaks_ppm"][2] = 400.0
    serve(moved)
    with pytest.raises(MethodologyError, match="not the rule's"):
        load_element_scales()
    uncited = json.loads(json.dumps(document))
    uncited["elements"]["Cu"]["crust"]["source"] = "somebody"
    serve(uncited)
    with pytest.raises(ValueError, match="not cited"):
        load_element_scales()
    both = json.loads(json.dumps(document))
    both["unusable_on_pxrf"]["Cu"] = "a reason"
    serve(both)
    with pytest.raises(ValueError, match="both scaled and unusable"):
        load_element_scales()


def test_the_accuracy_sheets_unusable_elements_and_unscaled_ones_are_not_offered():
    scales = load_element_scales()
    offered, refused = drill_pxrf_tracks.offered_elements(["Cu", "Mo", "Au", "Ag", "Zn"], scales)
    assert offered == ["Cu", "Zn"]
    assert set(refused) == {"Mo", "Au", "Ag"}
    assert "accuracy sheet" in refused["Mo"] and "OREAS 502d" in refused["Ag"]
    assert "no fixed scale" in refused["Au"]


def test_the_trace_colour_is_one_no_data_is_drawn_in():
    from skimage.color import deltaE_ciede2000, rgb2lab

    def lab(colours):
        return rgb2lab(np.asarray(colours, float).reshape(-1, 1, 3)).reshape(-1, 3)

    trace = lab([color_ramps.hex_to_rgb(color_ramps.DRILL_TRACE_COLOUR)])

    def nearest(colours):
        return float(deltaE_ciede2000(np.repeat(trace, len(colours), 0), lab(colours)).min())

    def ramp(key):
        return [color_ramps.sample(key, t) for t in np.linspace(0, 1, 65)]

    geology = [
        matplotlib.colormaps[name](i)[:3]
        for name in color_ramps.GEOLOGY_PALETTES
        for i in range(matplotlib.colormaps[name].N)
    ]
    # Far from the pXRF classes and samples (YlOrRd) and resistivity (viridis), the
    # chargeability, susceptibility, magnetic and terrain palettes, and apart from every
    # geology unit.
    assert nearest(ramp("element_classes")) > 30 and nearest(ramp("resistivity")) > 30
    for key in ("chargeability", "susceptibility", "magnetic_field", "signed_geophysics",
                "geochemistry", "hillshade"):  # fmt: skip
        assert nearest(ramp(key)) > 15, key
    assert nearest(geology) > 10
    style = drillhole_style({})
    assert style["actual_color"] == list(color_ramps.hex_to_rgb(color_ramps.DRILL_TRACE_COLOUR))
    assert style["planned_color"] != style["actual_color"]


def test_the_classes_take_the_geochemistry_palette_at_their_middles():
    scales = load_element_scales()
    # The core pXRF classes read on the ramp every concentration of a view is drawn on.
    assert color_ramps.PALETTE_NAMES[scales.palette] == "YlOrRd"
    assert color_ramps.stops(scales.palette) == color_ramps.stops("geochemistry")
    colours = color_ramps.class_colours(scales.palette, len(scales.classes))
    ylorrd = matplotlib.colormaps["YlOrRd"]
    # The standard's ramp is YlOrRd resampled at 257 stops, a step at most off its source.
    np.testing.assert_allclose(
        colours, [ylorrd((i + 0.5) / 6)[:3] for i in range(6)], atol=2.5 / 255
    )
    record = drill_pxrf_tracks.scale_record(scales, ["Zn", "Cu"], {"Mo": "why"}, REFERENCE)
    assert record["opening"] == ["Cu"] and record["palette"] == "YlOrRd"
    assert [item["element"] for item in record["elements"]] == ["Zn", "Cu"]
    assert [item["colour"] for item in record["classes"]] == [list(c) for c in colours]
    assert record["not_offered"] == [{"element": "Mo", "reason": "why"}]


def _composite(hole, element, start, series, value, **extra):
    row = {
        "hole_id": hole,
        "from_m": float(start),
        "to_m": float(start + 2),
        "value_ppm": value,
        "value_coverage": 1.0,
        "converted_share": 0.0,
        "converted_coverage": 1.0,
        "censored": 0.0,
        "censored_bound_ppm": 0.0,
        "element": element,
        "source": series,
        "series": series,
    }
    return row | extra


def database_run(
    folder: Path, *, holes: dict[str, tuple[float, float]] | None = None, epsg: int = 32649
) -> Path:
    """A sealed ``drilling.database`` run of two holes read by Vanta 801119 (the reference),
    Vanta 804716 and a Bruker. Cu: DH1 is on the reference scale over 0-4 m, the Bruker alone
    reads 4-6 m and its Cu does not convert; DH2 reads 400 ppm as DH1 does at 2-4 m. Zn: the
    Bruker's converts in DH1 by DH1's own pairs, refused when pooled; the 4-6 m composite is
    part below detection. Fe: DH2's last composite runs past its 9 m length."""

    csv = folder / "csv"
    csv.mkdir(parents=True)
    rows = [
        _composite("DH1", "Cu", 0, SCALE, 30.0),
        _composite("DH1", "Cu", 0, REFERENCE, 30.0),
        _composite("DH1", "Cu", 2, SCALE, 400.0),
        _composite("DH1", "Cu", 2, REFERENCE, 400.0),
        _composite("DH1", "Cu", 2, "Bruker", 900.0),
        _composite("DH1", "Cu", 4, "Bruker", 3000.0),
        _composite("DH1", "Cu", 4, "Vanta 804716", 0.0, censored=1.0, censored_bound_ppm=1100.0),
        _composite("DH2", "Cu", 0, SCALE, 400.0),
        _composite("DH2", "Cu", 0, REFERENCE, 400.0),
        _composite("DH1", "Zn", 0, SCALE, 600.0, converted_share=1.0),
        _composite("DH1", "Zn", 0, "Bruker", 560.0),
        # Half below a 300 ppm limit: 100-250 ppm, across the 130 ppm break.
        _composite("DH1", "Zn", 4, SCALE, 100.0, censored=0.5, censored_bound_ppm=150.0),
        # Wholly below a 20 ppm limit: under 20 ppm, so in the lowest class whatever it is.
        _composite("DH1", "Zn", 6, SCALE, 0.0, censored=1.0, censored_bound_ppm=20.0),
        _composite("DH2", "Fe", 0, SCALE, 50_000.0),
        _composite("DH2", "Fe", 8, SCALE, 400_000.0),
        _composite("DH2", "Fe", 10, SCALE, 400_000.0),
        _composite("DH1", "Mo", 0, SCALE, 5.0),
    ]
    pd.DataFrame(rows).to_csv(csv / "pXRF_Composites.csv", index=False)
    relation = [
        {"instrument": "Bruker", "element": "Cu", "hole_id": None, "factor": 3.3, "log_sd": 0.2,
         "converted": False, "reason": "the holes' own factors differ"},
        {"instrument": "Bruker", "element": "Cu", "hole_id": "DH1", "factor": 1.5, "log_sd": 0.36,
         "converted": False, "reason": "5 depth(s) where both instruments detected it"},
        {"instrument": "Vanta 804716", "element": "Cu", "hole_id": None, "factor": 1.0,
         "log_sd": 0.0, "converted": False, "reason": "1 depth(s) where both detected it"},
        {"instrument": "Bruker", "element": "Zn", "hole_id": None, "factor": 1.1, "log_sd": 0.2,
         "converted": False, "reason": "the holes' own factors differ"},
        {"instrument": "Bruker", "element": "Zn", "hole_id": "DH1", "factor": 1.07, "log_sd": 0.1,
         "converted": True, "reason": None},
    ]  # fmt: skip
    pd.DataFrame(relation).to_csv(csv / "pXRF_Instrument_Relation.csv", index=False)
    (folder / SUMMARY).write_text(
        json.dumps({"core_pxrf": {"reference": REFERENCE}}), encoding="utf-8"
    )
    collars = holes or {"DH1": (685_000.0, 5_452_000.0), "DH2": (685_100.0, 5_452_000.0)}
    lengths = {"DH1": 12.0, "DH2": 9.0}
    pd.DataFrame(
        {"hole_id": list(collars), "length_m": [lengths[hole] for hole in collars]}
    ).to_csv(csv / "Collars.csv", index=False)
    specification = {
        "version": 1,
        "coordinate_mode": "projected",
        "epsg": epsg,
        "holes": [
            {
                "id": hole,
                "kind": "current",
                "e": e,
                "n": n,
                "z": 900.0,
                "depth_m": lengths[hole],
                "position_basis": "synthetic",
                "elevation_basis": "synthetic",
                "survey_record": "No downhole survey",
                "path_basis": "straight",
                "azimuth_reference": "grid",
                "surveys": [{"depth_m": 0.0, "azimuth_deg": 90.0, "dip_deg_below_horizontal": 60.0}],
            }
            for hole, (e, n) in collars.items()
        ],
        "logs": [
            {
                "hole_id": hole,
                "channels": [],
                "point_channels": [
                    {"key": f"pxrf_vanta_801119_cu_{hole}".rsplit("_", 1)[0], "label": "Cu",
                     "unit": "ppm", "instrument": REFERENCE,
                     "points": [{"depth_m": 1.0, "value": 30.0}]}
                ],
            }
            for hole in collars
        ],
    }  # fmt: skip
    (folder / "Drill_Log_Specification.json").write_text(
        json.dumps(specification), encoding="utf-8"
    )
    return folder


def _tracks(tmp_path, offered=("Cu", "Zn", "Fe")):
    run = read_run(database_run(tmp_path / "database"))
    return drill_pxrf_tracks.database_tracks(
        run, list(offered), load_element_scales(), {"DH1": 12.0, "DH2": 9.0}
    )


def test_a_value_takes_one_class_on_every_hole_and_unconverted_readings_none(tmp_path):
    tracks = _tracks(tmp_path)
    copper = {
        hole: next(t for t in items if t["element"] == "Cu") for hole, items in tracks.items()
    }
    a, b = copper["DH1"]["intervals"], copper["DH2"]["intervals"]
    # 400 ppm Cu is the same class (370-940 ppm) in both holes, whatever else either hole read.
    assert a[1]["class_index"] == b[0]["class_index"] == 3
    assert a[0]["class_index"] == 0 and a[0]["instrument"] == REFERENCE
    # The Bruker's 900 ppm beside the reference reading is listed, not drawn on the scale.
    assert a[1]["value_ppm"] == 400.0 and a[1]["readings"][0]["instrument"] == "Bruker"
    assert a[1]["readings"][0]["reason"].startswith("5 depth(s)")
    # 4-6 m only unconverted instruments read: kept as read, with neither value nor class.
    off = a[2]
    assert off["status"] == "not_converted" and off["value_ppm"] is None
    assert off["class_index"] is None
    assert {r["instrument"]: r["value_ppm"] for r in off["readings"]} == {
        "Bruker": 3000.0,
        "Vanta 804716": 0.0,
    }
    assert off["readings"][1]["censored_bound_ppm"] == 1100.0
    assert not any(reading["converted"] for reading in off["readings"])


def test_a_hole_converted_by_its_own_pairs_is_on_the_scale(tmp_path):
    zinc = next(t for t in _tracks(tmp_path)["DH1"] if t["element"] == "Zn")["intervals"]
    first = zinc[0]
    # Refused when pooled, the Bruker's Zn converts in DH1 by DH1's own pairs: on the scale, named as
    # converted, and never listed as a reading off the scale.
    assert first["status"] == "value" and first["converted_from"] == ["Bruker"]
    assert first["converted_share"] == 1.0 and first["readings"] == []
    # Part below detection: 100-250 ppm straddles the 130 ppm break, so its class is open.
    assert zinc[1]["status"] == "below_detection" and zinc[1]["class_index"] is None
    # Wholly below a 20 ppm limit: certainly under 130 ppm, so the lowest class.
    assert zinc[2]["status"] == "value" and zinc[2]["class_index"] == 0


def test_a_track_ends_at_its_holes_length_and_follows_the_scales_order(tmp_path):
    tracks = _tracks(tmp_path, offered=("Fe", "Cu"))
    iron = next(t for t in tracks["DH2"] if t["element"] == "Fe")["intervals"]
    # 8-10 m is cut at DH2's 9 m; 10-12 m lies beyond it and is not drawn.
    assert [(i["from_m"], i["to_m"]) for i in iron] == [(0.0, 2.0), (8.0, 9.0)]
    assert iron[1]["class_index"] == 5
    assert [t["element"] for t in tracks["DH2"]] == ["Fe", "Cu"]
    assert "Mo" not in {t["element"] for items in tracks.values() for t in items}


def test_the_view_draws_tracks_in_place_of_the_databases_pxrf_channels(tmp_path):
    from mining_pipeline.engine.workflows.drill_logs import LogSpecification
    from mining_pipeline.engine.workflows.interpretation_scene import _log_specification

    run = database_run(tmp_path / "database")
    out = tmp_path / "out"
    out.mkdir()
    path, drawn, _ = _log_specification(run, None, out, ["Cu", "Mo", "Au", "Zn"], epsg=32649)
    assert drawn["offered"] == ["Cu", "Zn"]
    assert set(drawn["not_offered"]) == {"Mo", "Au"}
    assert drawn["intervals"] == {"below_detection": 1, "not_converted": 1, "value": 5}
    spec = LogSpecification.model_validate_json(path.read_text(encoding="utf-8"))
    assert spec.element_scales is not None
    assert [item["element"] for item in spec.element_scales["elements"]] == ["Cu", "Zn"]
    logs = {item.hole_id: item for item in spec.logs}
    assert not logs["DH1"].point_channels and not logs["DH1"].channels
    assert [track.element for track in logs["DH1"].element_tracks] == ["Cu", "Zn"]


def _interval(start, status, value=None, klass=None, **extra):
    return {
        "from_m": float(start),
        "to_m": float(start + 2),
        "status": status,
        "value_ppm": value,
        "class_index": klass,
        "instrument": REFERENCE,
        "converted_from": [],
        "converted_share": 0.0,
        "coverage": 1.0,
        "censored_share": 0.0,
        "censored_bound_ppm": None,
        "readings": [],
    } | extra


def _element_track(element, intervals):
    return {"element": element, "unit": "ppm", "reference": REFERENCE, "intervals": intervals}


TRACK_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 const same=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
 try {
  showGround=showFloor=false;draw();
  const current=three.holeSymbols().filter(s=>holes[s.hole].kind==='current');
  check(current.length===2&&current.every(s=>same(s.pieces[0].colour,[1,0,1]))&&same(drillStyle.actual_color,[1,0,1]),'every current hole is neon magenta');
  check(same(drillLogs.ticked,['Cu'])&&drillLogs.active==='','the view opens on Cu beside bare traces');
  const classes=drillLogData.element_scales.classes.map(c=>c.colour);
  const strong=drillLogs.trackMeshes.filter(m=>same(m.colour,classes[3]));
  check(strong.length===1,'one class is one colour on every hole: 400 ppm Cu in both holes');
  check(drillLogs.trackMeshes.some(m=>m.hatch&&same(m.colour,drillStyle.missing_color)),'a reading off the reference scale is hatched grey');
  check(drillLogs.trackMeshes.every(m=>m.hatch||classes.some(c=>same(c,m.colour))||same(m.colour,drillStyle.qualified_color)),'tracks take only the classes, grey and hatching');
  const legend=document.getElementById('pxrf-legend').textContent;
  check(legend.includes('Cu (ppm)')&&legend.includes('Vanta 801119 scale')&&legend.includes('370–940')&&legend.includes('YlOrRd'),'the legend names the element, unit, scale and ranges: '+legend);
  const holesKey=document.getElementById('legend-layers').textContent;
  check(holesKey.includes('Current drill hole')&&!holesKey.includes('Historical drill hole'),'the legend names the current holes, and no historical one where none is drawn: '+holesKey);
  for(const element of ['Fe','Pb','Zn'])document.getElementById('pxrf-track-'+element).click();
  check(same(drillLogs.ticked,['Cu','Zn','Pb','Fe']),'tracks keep the scale order, not the order ticked: '+drillLogs.ticked);
  check(document.getElementById('pxrf-track-As').disabled,'no fifth track');
  check(document.getElementById('pxrf-legend').textContent.includes('Fe (ppm)'),'the legend shows every element drawn');
  document.getElementById('pxrf-track-Cu').click();
  check(!document.getElementById('pxrf-track-As').disabled,'a free place can be ticked again');
  document.getElementById('pxrf-track-Cu').click();
  check(same(drillLogs.ticked,['Cu','Zn','Pb','Fe']),'a track ticked again returns to its place');
  // Close enough that the tracks are drawn wider than their names, each is named above its
  // hole; farther off, names that would overlap give way.
  const collar=holes[0];camera.lookAt([collar.h.e-O[0],collar.h.n-O[1],(collar.z-O[2])*vexag]);
  let labels=[];for(let step=0;step<20;step++){draw();labels=[...document.querySelectorAll('#labels .track')].map(l=>l.textContent);if(['Cu','Zn','Pb','Fe'].every(e=>labels.includes(e)))break;camera.zoom(-200);}
  check(['Cu','Zn','Pb','Fe'].every(e=>labels.includes(e)),'each track is named above its hole: '+labels);
  // Beside the trace at 3 m down ACTUAL, in Cu's track: picked as that interval.
  const hole=holes[0],axis=[hole.h.e,0,-3],q=[axis[0]-O[0],axis[1]-O[1],(axis[2]-O[2])*vexag];
  const beside=SceneDrillLogs.trackPlace(q,[0,0,-1],0.5,drillView,drillStyle),world=[beside[0]+O[0],beside[1]+O[1],beside[2]/vexag+O[2]];
  const at=project(...world),onAxis=project(...axis);
  check(inspector.pick(onAxis.x,onAxis.y)?.key==='hole:0','the trace itself is the hole');
  const picked=inspector.pick(at.x,at.y);
  check(picked&&picked.key.startsWith('track:'),'the track is picked beside the trace: '+(picked&&picked.key));
  inspector.inspect(picked.key);
  const text=document.getElementById('feature-inspector').textContent;
  for(const word of ['Cu, core pXRF','2–4 m','400 ppm','Strong (370–940 ppm)','Vanta 801119','No: read by the reference instrument'])check(text.includes(word),'the interval names '+word+': '+text);
  const off=drillLogs.picks.find(p=>p.key.startsWith('track:')&&p.details().rows.some(([,v])=>v==='Not on the reference scale'));
  inspector.inspect(off.key);
  const offText=document.getElementById('feature-inspector').textContent;
  check(offText.includes('Bruker')&&offText.includes('3,000 ppm')&&offText.includes('5 depth(s)')&&offText.includes('None: not on the reference scale'),'an unconverted reading is shown as read, with why: '+offText);
  check(document.querySelector('#pxrf-tracks details').textContent.includes('pXRF Mo is unusable'),'the elements not offered say why');
  check(canvas.getContext('webgl2').getError()===0,'tracks and their picking leave WebGL clean');result.passed=true;
 }catch(error){result.error=String(error&&error.stack||error);}
 const output=document.createElement('pre');output.id='track-result';output.textContent=JSON.stringify(result);document.body.append(output);
},60));
"""


def test_the_view_draws_each_element_beside_the_trace_on_its_fixed_classes(tmp_path):
    """Neon traces, the opening element's track beside each hole, up to four tracks in the
    scale's order, one colour per class across holes, unconverted readings hatched, and each
    track interval picked beside the trace with its depth, value, class, instrument and
    conversion."""

    from mining_pipeline.products.scene_browser import render_scene_html
    from tests.helpers.browser import before_first_draw, browser_result, require_browser
    from tests.test_drill_browser_style import _local_scene

    browser = require_browser("core pXRF tracks beside the drill traces")
    unconverted = {
        "instrument": "Bruker",
        "value_ppm": 3000.0,
        "censored_share": 0.0,
        "censored_bound_ppm": 0.0,
        "coverage": 1.0,
        "converted": False,
        "reason": "5 depth(s) where both instruments detected it",
    }
    scene = _local_scene()
    actual = scene["drillholes"][0]
    actual["element_tracks"] = [
        _element_track(
            "Cu",
            [
                _interval(0, "value", 30.0, 0),
                _interval(2, "value", 400.0, 3),
                _interval(4, "not_converted", instrument="Bruker", readings=[unconverted]),
            ],
        ),
        _element_track("Zn", [_interval(0, "value", 600.0, 2)]),
        _element_track("Pb", [_interval(0, "below_detection", 20.0, censored_share=0.5)]),
        _element_track("Fe", [_interval(0, "value", 50_000.0, 0)]),
        _element_track("As", [_interval(0, "value", 12.0, 1)]),
    ]
    second: dict = dict(actual, id="SECOND", e=-24, e1=-24, kind="current")
    second["element_tracks"] = [_element_track("Cu", [_interval(0, "value", 400.0, 3)])]
    scene["drillholes"].append(second)
    scene["element_scales"] = drill_pxrf_tracks.scale_record(
        load_element_scales(),
        ["Cu", "Zn", "Pb", "Fe", "As"],
        {"Mo": "pXRF Mo is unusable"},
        REFERENCE,
    )
    page = before_first_draw(render_scene_html(scene), TRACK_CHECKS)
    path = tmp_path / "tracks.html"
    report = browser_result(
        browser,
        tmp_path,
        page,
        "track-result",
        window="1200,900",
        budget_ms=4000,
        timeout=60,
        path=path,
        url=path.as_uri(),
    )
    assert report == {"passed": True}, report
