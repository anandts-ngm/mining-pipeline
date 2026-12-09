"""The 3-D view's frame, geology, tools and ground: the ground grid, the floor, the MVI arrows
and the depth droppers in their colours, a dropper on every shown body that records its top,
labelled as the body is named; a geological surface drawn solid, picked, framed by its
row's zoom and drawn as a ghost while another layer is isolated; the slice, beyond which nothing
is drawn or picked, and the measured line, drawn through what lies in front of it;
a ground image lying flat where there is no terrain and edged where it is a surface's; a lost
graphics context, after which the page opens again as it was; and a device without blended transparency, on which see-through shells are drawn opaque and
the page says so."""

from __future__ import annotations

import numpy as np
import pytest
from shapely.geometry import box

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.image_kinds import ImageKind
from mining_pipeline.products.licence_scene import outline_overlay
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import ground_image
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_opening import _cube, _licence, _result, _sheet, _terrain
from tests.test_scene_value_drape import _drape

#: The colours the page gives its frame's lines (scene_page FRAME_LINES).
FRAME_RGB = {
    "grid": (0.55, 0.72, 0.88),
    "floor": (0.90, 0.72, 0.55),
    "arrows": (0.10, 0.95, 1.0),
    "droppers": (1.0, 0.88, 0.54),
}


def _gap(a, b) -> float:
    return float(np.abs(np.asarray(a, float) - np.asarray(b, float)).max())


def _frame_view() -> dict:
    """A flat terrain with no ground image; two shells 600 m apart, a magnetic one in the west
    with a measured part (its top 140 m deep, its magnetisation pointing east and 30 degrees
    down) and an IP one in the east; and a geological surface between them to the north."""

    scene = _licence()
    _terrain(scene)
    scene["bounds"].update(zmin=-300, zmax=20)
    part = {"part": 1, "closed": True, "volume_m3": 1_728_000.0,
            "strike_length_m": 120.0, "across_strike_width_m": 120.0, "vertical_extent_m": 120.0,
            "top_easting_m": -300.0, "top_northing_m": 0.0, "top_elevation_m": -140.0, "ground_elevation_m": 0.0,
            "depth_to_top_m": 140.0, "centroid_easting_m": -300.0, "centroid_northing_m": 0.0,
            "centroid_elevation_m": -200.0, "mean_inclination_deg": 30.0, "mean_declination_deg": 90.0}  # fmt: skip
    scene["bodies"] = [
        {"name": "West", "quantity": "susceptibility", "level": 0.01, "unit": "SI",
         "colour": [0.85, 0.15, 0.15], "parts": [part],
         **encode_display_surface(*_cube((-300.0, 0.0, -200.0), 60.0))},
        {"name": "East", "quantity": "chargeability", "level": 12.5, "unit": "mV/V",
         "colour": [0.15, 0.3, 0.85], "parts": [],
         **encode_display_surface(*_cube((300.0, 0.0, -200.0), 60.0))},
    ]  # fmt: skip
    scene["geology"] = [
        {"name": "Granodiorite", "colour": [0.25, 0.6, 0.3], "visible_default": True,
         **encode_display_surface(*_sheet((0.0, 250.0, -100.0), 120.0))}
    ]  # fmt: skip
    return scene


def _one(tmp_path_factory, scene, script, name) -> dict:
    """``script``'s result in a page of its own."""

    return _result(tmp_path_factory.mktemp(name), scene, script, name)


FRAME = r"""
  groundOpacity=0;
  const off=()=>{showGround=showFloor=showArrows=showDepths=false;};
  off();camera.orient(0.6,0.9);camera.frame([0-O[0],0-O[1],(-150-O[2])*vexag],1800);
  // What a set of lines adds to the picture: the change it makes, summed over every pixel it
  // changes, and the colours there before it was drawn. A line blended over the backdrop moves
  // each pixel it covers towards its colour by its opacity times the pixel's share of it, so the
  // summed change points from the backdrop to the line's colour however multisampling spreads
  // the line. A dropper is drawn while its shell is shown; the other lines are measured with the
  // shells, which hide some, hidden.
  const turn={grid:()=>{showGround=true;},floor:()=>{showFloor=true;},arrows:()=>{showArrows=true;},droppers:()=>{showDepths=true;}};
  const change=(a,b)=>Math.abs(a[0]-b[0])+Math.abs(a[1]-b[1])+Math.abs(a[2]-b[2]);
  const near=(data,base,[e,n,z])=>{const p=project(e,n,z);let best=0;
   for(let dx=-2;dx<=2;dx++)for(let dy=-2;dy<=2;dy++)best=Math.max(best,change(rgb(data,p.x+dx,p.y+dy),rgb(base,p.x+dx,p.y+dy)));return best;};
  for(const set of Object.keys(turn)){off();visible[0]=visible[1]=set==='droppers';
   const base=pixels();turn[set]();const data=pixels();off();
   let n=0,mass=0;const added=[0,0,0],before=[0,0,0];
   for(let i=0;i<data.length;i+=4){const d=change(data.subarray(i,i+3),base.subarray(i,i+3));if(d<=6)continue;
    n++;mass+=d;for(let k=0;k<3;k++){added[k]+=data[i+k]-base[i+k];before[k]+=base[i+k];}}
   result[set]={n,mass,added,before:before.map(v=>n?v/n:0)};
   // The dropper runs straight up from the part's top to the ground, the arrow from its
   // centroid east and down: each is drawn where it lies.
   if(set==='droppers')result.dropperAt=near(data,base,[-300,0,-70]);
   if(set==='arrows')result.arrowAt=near(data,base,[-200,0,-200-75*100/130]);}
  done();
"""


def _cosine(a, b) -> float:
    a, b = np.asarray(a, float), np.asarray(b, float)
    return float(a @ b / np.linalg.norm(a) / np.linalg.norm(b))


@pytest.fixture(scope="module")
def frame(tmp_path_factory):
    return _one(tmp_path_factory, _frame_view(), FRAME, "frame-result")


def test_the_frames_lines_are_drawn_in_their_colours_where_they_lie(frame):
    result = frame
    for name, colour in FRAME_RGB.items():
        drawn = result[name]
        assert drawn["n"] > 30, (name, drawn)
        # What the lines add points from the backdrop to their colour.
        towards = np.array(colour) * 255 - drawn["before"]
        assert _cosine(drawn["added"], towards) > 0.97, (name, drawn)
    assert result["dropperAt"] > 60 and result["arrowAt"] > 60, result


def _dropper_view() -> dict:
    """Three bodies without measured parts, each a sphere 60 m across whose top lies 240 m below
    the flat ground, 400 m apart from west to east: a deposit body glowing for strong evidence, one
    too weak to glow, and a body of no deposit run (as a coincidence volume is) that records its
    top; and north of them a deposit body glowing for strong evidence whose top is at the
    ground."""

    from tests.test_scene_deposit_glow import _scene as _deposit_scene
    from tests.test_scene_deposit_glow import _sphere

    scene = _deposit_scene()
    strong, weak = scene["bodies"][1], scene["bodies"][3]
    plain = {key: value for key, value in strong.items() if key != "deposit"}
    plain.update(name="Coincidence", node_id="coincidence:0", quantity="coincidence")
    scene["bodies"] = [
        {**body, "depth_to_top_m": 240.0, "parts": [],
         **encode_display_surface(*_sphere((x, 0.0, -300.0), 60.0))}
        for body, x in ((strong, -400.0), (weak, 0.0), (plain, 400.0))
    ]  # fmt: skip
    scene["bodies"].append(
        {**strong, "name": "At the ground", "node_id": "deposit:at-ground", "depth_to_top_m": 0.0,
         "parts": [], **encode_display_surface(*_sphere((0.0, 300.0, -60.0), 60.0))}
    )  # fmt: skip
    return scene


DROPPERS = r"""
  groundOpacity=0;showGround=showFloor=false;showDepths=false;
  camera.orient(0,1.25);camera.frame([0-O[0],0-O[1],(-150-O[2])*vexag],1400);
  const middle=x=>[x,0,-120];
  const change=(a,b)=>Math.abs(a[0]-b[0])+Math.abs(a[1]-b[1])+Math.abs(a[2]-b[2]);
  const near=(data,base,point)=>{const p=project(...point);let best=0;
   for(let dx=-2;dx<=2;dx++)for(let dy=-2;dy<=2;dy++)best=Math.max(best,change(rgb(data,p.x+dx,p.y+dy),rgb(base,p.x+dx,p.y+dy)));return best;};
  // The depths written: a body's own depth label, or a deposit body's name carrying its depth.
  const depths=()=>{draw();return [...document.querySelectorAll('#labels .depth, #labels .deposit')].map(l=>l.textContent).filter(t=>t.includes('240 m'));};
  const xs=[-400,0,400],base=pixels();result.closed=depths();
  showDepths=true;const data=pixels();result.drawn=xs.map(x=>near(data,base,middle(x)));result.labels=depths();
  // The weak body's dropper is labelled while the pointer rests on it, while its details are open
  // and while Label everything is on, as its name is.
  hoverBody('body:1');result.hovered=depths();hoverBody(null);
  inspector.inspect('body:1');result.inspected=depths();window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));
  labelEverything=true;result.everything=depths();labelEverything=false;
  // Hidden, a body takes its dropper with it.
  visible[0]=false;const hidden=pixels();result.hidden=near(hidden,base,middle(-400));visible[0]=true;
  result.table=!!document.getElementById('parts-table');result.atGround=bodyTop(3);
  done();
"""


def test_every_shown_body_that_records_its_top_has_a_dropper_labelled_as_it_is_named(
    tmp_path_factory,
):
    """Depth-to-top droppers, off when the page opens, draw a line from the top of every shown
    body without measured parts that records its depth to top, deposit bodies and coincidence
    volumes alike, up to the ground (the owner's request of 9 December 2026). Each is labelled
    with that depth as the body is named, a deposit body's on its name: a body too weak to glow
    only while the pointer rests on it, while its details are open or while Label everything is
    on. A body whose top is at the
    ground has none, as its dropper would be a point and its label would stand on its name. The
    bodies are not added to the table of shell parts, which is offered only where a shell has
    measured parts."""

    result = _one(tmp_path_factory, _dropper_view(), DROPPERS, "dropper-result")
    assert result["closed"] == [], result
    assert all(drawn > 60 for drawn in result["drawn"]), result
    named = [label for label in result["labels"] if label != "240 m"]
    assert result["labels"].count("240 m") == 1 and len(named) == 1, result
    assert named[0].startswith("#2 ") and named[0].endswith(" · top 240 m below ground"), result
    for state in ("hovered", "inspected", "everything"):
        labels = result[state]
        assert labels.count("240 m") == 1 and len(labels) == 3, (state, result)
        assert all(label.endswith("top 240 m below ground") for label in labels if label != "240 m")
    assert result["hidden"] <= 6, result
    assert result["table"] is False and result["atGround"] is None, result


GEOLOGY = r"""
  groundOpacity=0;showGround=showFloor=false;camera.orient(0,0);camera.frame([0-O[0],100-O[1],(-100-O[2])*vexag],900);
  const box=canvas.getBoundingClientRect();
  const read=()=>{const data=pixels();return {sheet:at(data,[60,300,-100]),beside:at(data,[200,300,-100])};};
  const pick=()=>{const p=project(60,300,-100);return inspector.pick(box.left+p.x,box.top+p.y)?.key??null;};
  result.shown=read();result.picked=pick();
  geoVisible[0]=false;result.hidden=read();geoVisible[0]=true;
  result.box=layerPoints('geology:0');
  // While a shell is isolated the surface is a ghost, which is never picked.
  isolate('body',0);result.ghost=read();result.ghostPicked=pick();
  done();
"""


@pytest.fixture(scope="module")
def geology(tmp_path_factory):
    return _one(tmp_path_factory, _frame_view(), GEOLOGY, "geology-result")


def test_a_geological_surface_is_drawn_picked_framed_and_ghosted(geology):
    result = geology
    shown, backdrop = result["shown"]["sheet"], result["hidden"]["sheet"]
    # Drawn solid in its green, lit; where it is hidden, the backdrop.
    assert shown[1] > shown[0] + 40 and shown[1] > shown[2] + 40, result
    assert _gap(backdrop, result["hidden"]["beside"]) < 12, result
    assert result["picked"] == "geology:0"
    # Its row's zoom frames its box.
    assert np.allclose(result["box"], [[-120, 130, -100], [120, 370, -100]]), result["box"]
    # A ghost lies between the backdrop and the solid surface, much nearer the backdrop.
    assert 0 < _gap(result["ghost"]["sheet"], backdrop) < 0.4 * _gap(shown, backdrop), result
    assert result["ghostPicked"] is None, result


SLICE = r"""
  groundOpacity=0;showGround=showFloor=false;camera.orient(0,0);camera.frame([0-O[0],0-O[1],(-150-O[2])*vexag],1400);
  const box=canvas.getBoundingClientRect();
  const read=()=>{const data=pixels(),pick=e=>{const p=project(e,0,-140);return inspector.pick(box.left+p.x,box.top+p.y)?.key??null;};
   return {west:at(data,[-300,0,-140]),east:at(data,[300,0,-140]),picks:[pick(-300),pick(300)]};};
  result.whole=read();visible[0]=visible[1]=false;result.empty=read();visible[0]=visible[1]=true;
  // A vertical slab 200 m thick through the eastern shell, then everything above RL -300 cut away.
  clip={mode:1,n:[1,0],c:[300-O[0],0-O[1]],w:200};result.slab=read();
  clip={mode:2,z:-300-O[2]};result.above=read();clip={mode:0};
  // The measured line, beneath the western shell, is drawn through it.
  const row=()=>{const data=pixels(),p=project(-300,0,-300);return [-2,-1,0,1,2].map(dy=>rgb(data,p.x,p.y+dy));};
  result.unmeasured=row();
  measurePoints=[[-500-O[0],0-O[1],(-300-O[2])*vexag],[-100-O[0],0-O[1],(-300-O[2])*vexag]];
  result.measured=row();measurePoints=[];
  done();
"""


@pytest.fixture(scope="module")
def sliced(tmp_path_factory):
    return _one(tmp_path_factory, _frame_view(), SLICE, "slice-result")


def test_the_slice_cuts_away_what_lies_beyond_it_and_the_measured_line_shows_through(sliced):
    result = sliced
    whole, empty, slab, above = (result[key] for key in ("whole", "empty", "slab", "above"))
    assert _gap(whole["west"], empty["west"]) > 60 and _gap(whole["east"], empty["east"]) > 60
    assert whole["picks"] == ["body:0", "body:1"], whole
    # The slab keeps the eastern shell alone, and nothing beyond it is picked.
    assert _gap(slab["west"], empty["west"]) < 12 and _gap(slab["east"], whole["east"]) < 12
    assert slab["picks"] == [None, "body:1"], slab
    # Cut away above RL -300, both shells are gone.
    assert _gap(above["west"], empty["west"]) < 12 and _gap(above["east"], empty["east"]) < 12
    assert above["picks"] == [None, None], above
    # The measured line, in its yellow green, over the shell that hides where it runs.
    pairs = zip(result["measured"], result["unmeasured"], strict=True)
    drawn, hidden = max(pairs, key=lambda pair: _gap(*pair))
    assert _gap(drawn, hidden) > 60 and drawn[1] > 150 and drawn[1] - drawn[2] > 60, result


def _flat_view() -> dict:
    """No terrain: a surface's image over a square 800 m across, its west half a third opaque and
    its east half four fifths, lying flat at the ground's RL; a picture of the same; and a grid
    drawn from its values with its contours (test_scene_value_drape's), with the outline layer
    of the same contours."""

    scene = _licence()
    scene["terrain"] = None
    scene["surface_elevation_m"] = 0.0
    scene["bodies"] = []
    rgba = np.zeros((8, 8, 4), np.uint8)
    rgba[...] = (40, 200, 220, 0)
    rgba[:, :4, 3] = 90
    rgba[:, 4:, 3] = 200
    extent = (-400.0, -400.0, 400.0, 400.0)
    _scale, grid = _drape()
    scene["surfaces"] = [
        {"name": "Surface", "extent": list(extent), **ground_image(rgba, extent, kind=ImageKind.SURFACE)},
        {"name": "Picture", "extent": list(extent), "visible_default": False,
         **ground_image(rgba, extent, kind=ImageKind.PICTURE)},
        {**grid, "visible_default": False},
    ]  # fmt: skip
    ribbon = outline_overlay("Ribbon", [("edge", box(-250, 50, 250, 150))], "#ff0000")
    assert ribbon is not None
    scene["overlays"] = [
        {**ribbon, "category": "magnetics", "visible_default": True, "contours_of": "grid"}
    ]
    return scene


FLAT = r"""
  groundOpacity=1;showGround=showFloor=false;camera.orient(0,0);camera.frame([0-O[0],0-O[1],0-O[2]],1400);
  // In plan, along one row of the screen (one shade of the backdrop's gradient): in the image's
  // west and east halves, and beyond it.
  const read=()=>{const data=pixels();return {west:at(data,[-200,0,0]),east:at(data,[200,0,0]),beyond:at(data,[600,0,0])};};
  const ready=(index,then)=>{surfaceIndex=index;const wait=guard(()=>{if(surfaces[index].status!=='ready'){draw();setTimeout(wait,20);return;}then();});wait();};
  // The darkest of the pixels within two of a point, as a contour a pixel wide lying between two
  // pixels darkens both by half.
  const darkest=(data,e,n)=>{const p=project(e,n,0);let dark=255;for(let dx=-2;dx<=2;dx++)dark=Math.min(dark,Math.max(...rgb(data,p.x+dx,p.y)));return dark;};
  ready(0,()=>{result.surface=read();
   ready(1,()=>{result.picture=read();
    ready(2,()=>{const data=pixels();result.contour={on:darkest(data,150,0),between:darkest(data,250,0),covered:valueDrape.covers(S.overlays[0],surfaceIndex)};
     surfaceIndex=-1;result.none=read();done();});});});
"""


@pytest.fixture(scope="module")
def flat(tmp_path_factory):
    return _one(tmp_path_factory, _flat_view(), FLAT, "flat-result")


def test_without_terrain_an_image_lies_flat_as_over_the_terrain(flat):
    result = flat
    surface, picture, none = (result[key] for key in ("surface", "picture", "none"))
    backdrop = none["east"]
    # Lying flat over its extent and nowhere beyond it; with None chosen there is no ground.
    assert _gap(surface["beyond"], backdrop) < 12 and _gap(none["west"], backdrop) < 12, result
    # A surface's image is edged where it is half opaque: its colour where it is more; where it
    # is less, with no relief beneath it, nothing.
    red, green, blue = surface["east"]
    assert green > red + 80 and blue > red + 80, surface
    assert _gap(surface["west"], backdrop) < 12, surface
    # A picture is not edged: it is drawn wherever it is not wholly clear.
    assert _gap(picture["west"], surface["east"]) < 12, picture
    # A grid drawn from its values carries its contours, which stand in for the outline layer
    # of the same contours: the heavier one at 45 nT, a black line north to south at 150 m east.
    contour = result["contour"]
    assert contour["covered"] is True and contour["on"] < 60 < contour["between"] - 60, contour


LOST = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const done=()=>{const out=document.createElement('pre');out.id='lost';out.textContent=JSON.stringify(result);document.body.append(out);};
 try{
  const context=canvas.getContext('webgl2');
  const phase=window.name?JSON.parse(window.name):null;
  if(phase){
   draw();window.name='';
   Object.assign(result,{lost:phase,vexag,west:!!visible[0],warningHidden:document.getElementById('warn').hidden,glError:context.getError()});
   done();return;
  }
  document.querySelector('input[data-i="0"]').click();
  document.getElementById('vex').value='1.7';document.getElementById('vex').dispatchEvent(new Event('input'));
  const extension=context.getExtension('WEBGL_lose_context');
  canvas.addEventListener('webglcontextlost',()=>setTimeout(()=>{
   const warning=document.getElementById('warn'),lost={warning:warning.hidden?'':warning.textContent,drawError:null};
   try{draw();}catch(e){lost.drawError=String(e);}
   window.name=JSON.stringify(lost);extension.restoreContext();},60),{once:true});
  extension.loseContext();return;
 }catch(e){result.error=String(e&&e.stack||e);}
 done();
},300));
"""


def test_after_a_lost_context_the_page_opens_again_as_it_was(tmp_path):
    browser = require_browser("a lost graphics context")
    page = before_first_draw(render_scene_html(_frame_view()), LOST)
    result = browser_result(browser, tmp_path, page, "lost", budget_ms=10000, timeout=60)
    assert "error" not in result, result
    # While lost the page draws nothing, says why and fails at nothing.
    assert result["lost"] == {
        "warning": "The graphics context was lost. The view will recover when the device is available.",
        "drawError": None,
    }, result
    # Opened again, drawing without error, its controls as the reader left them: the western
    # shell hidden and the heights stretched.
    assert result["glError"] == 0 and result["warningHidden"] is True, result
    assert result["west"] is False and result["vexag"] == pytest.approx(1.7), result


#: Ahead of the page's own scripts: a device whose WebGL 2 draws into no half-float or float
#: target.
NO_HALF_FLOAT = r"""<script>
(()=>{const own=WebGL2RenderingContext.prototype.getExtension;
 WebGL2RenderingContext.prototype.getExtension=function(name){return /^(EXT_color_buffer_half_float|EXT_color_buffer_float)$/.test(name)?null:own.call(this,name);};})();
</script>"""

OPAQUE = r"""
  groundOpacity=0;showGround=showFloor=false;camera.orient(0,0);camera.frame([0-O[0],0-O[1],(-150-O[2])*vexag],1400);
  const read=()=>{const data=pixels();return [at(data,[-300,0,-140]),at(data,[300,0,-140])];};
  bodyAlpha=1;result.solid=read();bodyAlpha=.4;result.see=read();
  result.status=document.getElementById('transparency-status').textContent;
  done();
"""


@pytest.mark.parametrize("blending", [True, False])
def test_without_blended_transparency_see_through_shells_are_drawn_opaque(tmp_path, blending):
    scene = _frame_view()
    scene["geology"] = []
    head = "" if blending else NO_HALF_FLOAT
    result = _result(tmp_path, scene, OPAQUE, "opaque-result", head=head)
    gap = max(_gap(see, solid) for see, solid in zip(result["see"], result["solid"], strict=True))
    if blending:
        assert result["status"] == "" and gap > 30, result
    else:
        assert result["status"] == (
            "Opaque surfaces: this device does not support blended transparency."
        ), result
        assert gap <= 3, result
