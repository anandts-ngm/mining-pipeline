"""How the 3-D view draws a ground image: in its own colours and unlit as the page opens, each
pixel whole close up, or blended between its pixels where the image is a picture of the ground;
far off, a continuous image filtered between its mipmap levels and a class map read by its
nearest pixel, so its classes never blend into a colour no class has; and shaded by the relief
only while the reader asks."""

import numpy as np
import pytest

from mining_pipeline.products.image_kinds import ImageKind
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import ground_image
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene

#: The image's extent (west, south, east, north), in metres.
EXTENT = (-100.0, -100.0, 100.0, 100.0)

#: Run in the page once its ground image has arrived: the colours drawn in plan close up at
#: ``__NEAR__`` (east, north), shaded and unshaded again, and far off at the image's middle and
#: the eight pixels round it.
GROUND = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 const done=()=>{const out=document.createElement('pre');out.id='ground';out.textContent=JSON.stringify(result);document.body.append(out);};
 const context=canvas.getContext('webgl2');
 const wait=()=>{try{if(!(three&&three.pending()===0&&three.state('ground:0')==='ready')){draw();setTimeout(wait,20);return;}
  S.bodies.forEach((_,i)=>{visible[i]=false;});(S.geology||[]).forEach((_,i)=>{geoVisible[i]=false;});
  showHoles=showGround=showFloor=false;camera.orient(0,0);
  const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);return data;};
  const rgb=(data,x,y)=>{const i=4*((canvas.height-1-Math.round(y))*canvas.width+Math.round(x));return [data[i],data[i+1],data[i+2]];};
  const at=(data,[e,n])=>{const p=project(e,n,GZ(e,n));return rgb(data,p.x,p.y);};
  const middle=[0-O[0],0-O[1],(GZ(0,0)-O[2])*vexag];
  camera.frame(middle,300);
  result.near=__NEAR__.map(point=>at(pixels(),point));
  shadeDrapes=true;result.shaded=__NEAR__.map(point=>at(pixels(),point));
  shadeDrapes=false;result.unshaded=__NEAR__.map(point=>at(pixels(),point));
  result.label=document.getElementById('shd').parentElement.textContent.trim();
  camera.frame(middle,16000);
  const data=pixels(),c=project(0,0,GZ(0,0));result.far=[];
  for(let dy=-1;dy<=1;dy++)for(let dx=-1;dx<=1;dx++)result.far.push(rgb(data,c.x+dx,c.y+dy));
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 done();};
 wait();
},300));
"""

#: Where the image is read close up (east, north): in its north-west pixel, and a quarter of a
#: pixel either side of the line between its two northern pixels.
NEAR = [(-75.0, 75.0), (-25.0, 50.0), (25.0, 50.0)]


def _drawn(tmp_path, rgba: np.ndarray, **kinds) -> dict:
    browser = require_browser("a ground image drawn by three.js")
    scene = _scene()
    scene["surfaces"] = [
        {"name": "Ground", "extent": list(EXTENT), **ground_image(rgba, EXTENT, **kinds)}
    ]
    checks = GROUND.replace("__NEAR__", str([list(point) for point in NEAR]))
    page = before_first_draw(render_scene_html(scene), checks)
    result = browser_result(browser, tmp_path, page, "ground", budget_ms=6000)
    assert "error" not in result and result["glError"] == 0, result
    return result


def _two_by_two() -> np.ndarray:
    rgba = np.zeros((2, 2, 4), np.uint8)
    rgba[..., 0], rgba[..., 3] = [[30, 200], [90, 160]], 255
    return rgba


def _checker(size: int = 64) -> np.ndarray:
    rgba = np.zeros((size, size, 4), np.uint8)
    rgba[..., :3] = 255 * ((np.add.outer(np.arange(size), np.arange(size)) % 2)[..., None])
    rgba[..., 3] = 255
    return rgba


@pytest.mark.parametrize("kind", [ImageKind.DATA, ImageKind.PICTURE])
def test_a_ground_image_opens_unlit_in_its_own_colours_each_pixel_whole_unless_a_picture(
    tmp_path, kind
):
    """A ground image is drawn in its legend's own colours when the page opens. A data image is
    drawn by nearest pixel close up, each cell whole; a picture of the ground (the hillshade, a
    natural colour) is blended between its pixels. Shade drapes by terrain, under Display,
    darkens it by the light, and switched off leaves it unlit again."""

    result = _drawn(tmp_path, _two_by_two(), kind=kind)
    corner, west, east = (red for red, _, _ in result["near"])
    assert abs(corner - 30) <= 2, result["near"]
    if kind is ImageKind.DATA:
        assert abs(west - 30) <= 2 and abs(east - 200) <= 2, result["near"]
    else:
        # A quarter of a pixel from the line between pixels of 30 and 200, blended linearly.
        assert abs(west - 72.5) <= 6 and abs(east - 157.5) <= 6, result["near"]
    assert sum(map(sum, result["shaded"])) < sum(map(sum, result["near"])) - 6, result
    assert result["unshaded"] == result["near"], result
    assert result["label"] == "Shade drapes by terrain"


@pytest.mark.parametrize("classes", [False, True])
def test_far_off_a_continuous_image_is_filtered_and_a_class_map_keeps_its_classes(
    tmp_path, classes
):
    """A black and white checker of one pixel's squares, seen from so far that many of its pixels
    fall in each of the screen's: filtered between its mipmap levels it is grey; as a class map,
    read by its nearest pixel, each pixel on the screen is one class, black or white."""

    result = _drawn(tmp_path, _checker(), classes=classes)
    far = np.array(result["far"])
    if classes:
        assert np.all((far < 30) | (far > 225)), far
    else:
        assert np.all((far > 60) & (far < 196)), far
