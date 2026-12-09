"""The areas' outlines in every licence's view: a thin dashed black line without a casing (the
owner's request of 9 December 2026), whose dashes keep their size on the screen as the camera
zooms, and a legend swatch of the same dashes."""

from __future__ import annotations

import numpy as np
from shapely.geometry import box

from mining_pipeline.products import licence_scene
from mining_pipeline.products.image_kinds import ImageKind
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import ground_image
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_scene_opening import _licence, _terrain


def test_the_areas_overlay_is_a_dashed_black_line():
    overlay = licence_scene.area_overlay([("North", box(-600, 0, 600, 400))])
    assert overlay is not None
    assert (overlay["line_style"], overlay["label_role"]) == ("dashed", "area")
    assert [item["colour"] for item in overlay["classes"]] == [[0.0, 0.0, 0.0]]
    # Without a style an outline stays a solid ribbon.
    solid = licence_scene.outline_overlay("Areas", [("North", box(0, 0, 1, 1))], "#000000")
    assert solid is not None and "line_style" not in solid


DOTS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const done=()=>{const out=document.createElement('pre');out.id='dots';out.textContent=JSON.stringify(result);document.body.append(out);};
 const wait=()=>{try{const ground=surfaces[surfaceIndex];if(!ground||ground.status!=='ready'||!overlayFeatures.length){draw();setTimeout(wait,20);return;}
  showGround=showFloor=false;camera.orient(0,0);camera.frame([0-O[0],0-O[1],(GZ(0,0)-O[2])*vexag],700);
  // The dark runs along the area's southern edge, a horizontal line on the screen in plan, how
  // many pixels across the line is at the middle of its first dash, and how many pixels beside
  // it are lighter than the ground, as a light casing would be.
  const read=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);canvas.getContext('webgl2').readPixels(0,0,canvas.width,canvas.height,WebGL2RenderingContext.RGBA,WebGL2RenderingContext.UNSIGNED_BYTE,data);
   const dark=(x,y)=>{const i=4*((canvas.height-1-y)*canvas.width+x);return (data[i]+data[i+1]+data[i+2])/3<100;};
   const a=project(-500,0,GZ(-500,0)),b=project(500,0,GZ(500,0)),y=Math.round(a.y),x0=Math.max(2,Math.ceil(a.x)),x1=Math.min(canvas.width-3,Math.floor(b.x));
   const runs=[];let start=-1;for(let x=x0;x<=x1;x++){if(dark(x,y)){if(start<0)start=x;}else if(start>=0){runs.push([start,x-start]);start=-1;}}
   const first=runs[1]||runs[0],mid=first?first[0]+Math.floor(first[1]/2):x0;let across=0,cased=0;for(let dy=-8;dy<=8;dy++){if(dark(mid,y+dy))across++;const i=4*((canvas.height-1-y-dy)*canvas.width+mid);if(Math.min(data[i],data[i+1],data[i+2])>235)cased++;}
   let darkest=255;for(let x=x0;x<=x1;x++){const i=4*((canvas.height-1-y)*canvas.width+x);darkest=Math.min(darkest,Math.max(data[i],data[i+1],data[i+2]));}
   return {lengths:runs.map(r=>r[1]),starts:runs.map(r=>r[0]),across,cased,darkest,span:x1-x0};};
  result.far=read();camera.zoom(-1000);result.near=read();
  result.swatches=[...document.querySelectorAll('#legend .sw.dashed')].map(s=>s.style.getPropertyValue('--dash'));
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 done();};
 wait();
},300));
"""


def _median_gap(starts):
    return float(np.median(np.diff(starts)))


def test_the_dashes_keep_their_size_on_the_screen_as_the_camera_zooms(tmp_path):
    browser = require_browser("the areas' dashed outline")
    scene = _licence()
    _terrain(scene)
    rgba = np.zeros((10, 20, 4), np.uint8)
    rgba[...] = (220, 210, 190, 255)
    scene["surfaces"] = [{"name": "Natural colour", "extent": [-1000, -500, 1000, 500], **ground_image(rgba, (-1000, -500, 1000, 500), kind=ImageKind.PICTURE)}]  # fmt: skip
    overlay = licence_scene.outline_overlay(
        "Areas",
        [("North", box(-600, 0, 600, 400))],
        licence_scene.AREA_OUTLINE_COLOUR,
        line_style=licence_scene.AREA_OUTLINE_STYLE,
    )
    assert overlay is not None
    scene["overlays"] = [{**overlay, "category": "context"}]
    page = before_first_draw(render_scene_html(scene), DOTS)
    result = browser_result(browser, tmp_path, page, "dots", window="1200,800", budget_ms=6000)
    assert "error" not in result and result["glError"] == 0, result
    far, near = result["far"], result["near"]
    # The camera came in close: the same ground spans far more of the screen.
    assert near["span"] > 1.5 * far["span"] or near["span"] > 1000, result
    for view in (far, near):
        # Many dashes, black, on 60 % of a period of ten to twenty pixels however near the camera
        # is, one or two pixels across and no light casing beside them.
        assert len(view["lengths"]) > 15, view
        assert 5 <= np.median(view["lengths"]) <= 13, view
        assert 9.5 <= _median_gap(view["starts"]) <= 21, view
        assert 1 <= view["across"] <= 3 and view["darkest"] < 30, view
        assert view["cased"] == 0, view
    # The legend's swatch for the outline is a row of the same black dashes.
    assert result["swatches"] == ["rgb(0,0,0)"], result
