"""A sample layer ticked in the licence's 3-D view shows its samples however far off it is seen."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.laboratory import passing_gate
from tests.test_interpretation_scene import EPSG, SOUTH, WEST, _terrain

#: A licence 30 km across, so a sample's 12 m marker at its own size is a fraction of a pixel in
#: the view that frames it.
SIZE, CELL = 60, 500.0
#: Samples kilometres apart, so each one's pixels are told apart in that view.
SAMPLES = [(WEST + 6_000.0, SOUTH + 6_000.0), (WEST + 15_000.0, SOUTH + 13_000.0)]
SAMPLES += [(WEST + 24_000.0, SOUTH + 21_000.0)]


def _view(tmp_path: Path) -> tuple[dict, Path]:
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.engine.workflows.interpretation_scene import execute

    boundary = tmp_path / "licence.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(WEST + 1_000, SOUTH + 1_000, WEST + 29_000, SOUTH + 29_000)],
        crs=f"EPSG:{EPSG}",
    ).to_file(boundary, driver="GPKG")
    spec = tmp_path / "scene.json"
    spec.write_text(
        json.dumps(
            {
                "project": "Wide licence",
                "epsg": EPSG,
                "terrain": str(_terrain(tmp_path / "dem.tif", size=SIZE, cell=CELL)),
                "boundary": str(boundary),
                "elements": ["Cu"],
                "terrain_cells": 32,
                "standard_exceptions": {
                    "terrain_cells": "a small test terrain",
                    "elements": "the test samples hold Cu alone",
                },
            }
        ),
        encoding="utf-8",
    )
    run = tmp_path / "pxrf"
    run.mkdir()
    pd.DataFrame(
        {
            "population": "field", "area": "Field", "sample_id": ["S0", "S1", "S2"],
            "easting": [e for e, _ in SAMPLES], "northing": [n for _, n in SAMPLES],
            "instrument": "Bruker", "Cu_ppm": [50.0, 500.0, 5000.0],
            "Cu_raw": ["50", "500", "5000"],
        }
    ).to_csv(run / "pXRF_samples.csv", index=False)  # fmt: skip
    passing_gate(run, "field", ["Cu"])
    facts = execute(spec, tmp_path / "out", pxrf_run=run)
    return facts, tmp_path / "out" / facts["html"]


@pytest.mark.parametrize("engine", ["webgl", "three"])
def test_a_ticked_sample_layer_shows_every_sample_far_off_and_close_up(tmp_path, engine):
    """Ticking a sample layer changes the picture at every sample: in the licence-wide view,
    where a marker at its own size would be a fraction of a pixel, each grows to several pixels
    across; close up a marker covers the ground around its sample. three.js draws them as the
    page's own WebGL does."""

    from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain
    from mining_pipeline.products.licence_scene import POINT_RADIUS_M

    facts, page = _view(tmp_path)
    ground = SceneRasterTerrain(tmp_path / "dem.tif", epsg=EPSG, fallback=np.nan)
    assert facts["layers"]["sample_layers"] == 1
    payload = json.loads(
        page.read_text(encoding="utf-8")
        .split('<script id="scene" type="application/json">', 1)[1]
        .split("</script>", 1)[0]
    )
    (layer,) = payload["textured"]
    assert layer["marker_radius_m"] == POINT_RADIUS_M
    browser = require_browser("sample markers in the 3-D view")
    checks = (
        r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try {
  const samples=SAMPLES,box=document.querySelector('#layers-geochemistry input[data-tx]');
  const own=engineName!=='three',context=own?gl:canvas.getContext('webgl2');
  const arrived=()=>own?textured[0].tex&&textured[0].count:three.state('textured:0')==='ready'&&three.pending()===0;
  const grab=()=>{draw();const w=canvas.width,h=canvas.height,px=new Uint8Array(w*h*4);context.readPixels(0,0,w,h,context.RGBA,context.UNSIGNED_BYTE,px);return px;};
  // The pixels within ``half`` of each point ``lift`` metres above a sample's ground point (the
  // terrain raster's cell it stands on) that ticking the layer changes.
  const changed=(a,b,points,lift,half)=>points.map(([e,n,z])=>{const p=project(e,n,z+lift),w=canvas.width,h=canvas.height;if(!p)return -1;let c=0;
   for(let dy=-half;dy<=half;dy++)for(let dx=-half;dx<=half;dx++){const x=Math.round(p.x)+dx,y=h-1-Math.round(p.y)+dy;if(x<0||y<0||x>=w||y>=h)continue;
    const i=4*(y*w+x);if(Math.abs(a[i]-b[i])+Math.abs(a[i+1]-b[i+1])+Math.abs(a[i+2]-b[i+2])>30)c++;}return c;});
  const look=async frame=>{frame();const before=grab();box.click();
   for(let k=0;k<100;k++){draw();if(arrived())break;await new Promise(r=>setTimeout(r,50));}
   frame();const after=grab();box.click();return [before,after];};
  let [before,after]=await look(()=>openingView());
  result.licence=changed(before,after,samples,0,15);
  // Close up, seen nearly level: the marker's centre is covered, and a point twice its size
  // above the ground, above its apex at its own size, is not.
  const [e,n,z]=samples[1];
  [before,after]=await look(()=>{camera.orient(0,1.4);camera.frame([e-O[0],n-O[1],(z-O[2])*vexag],80);});
  result.centre=changed(before,after,[samples[1]],RADIUS/3,10)[0];
  result.above=changed(before,after,[samples[1]],2*RADIUS,3)[0];
  buildAbout();result.note=document.getElementById('about').textContent.includes('the sample markers grow');result.glError=context.getError();result.engine=engineName;
 } catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='markers';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""
    ).replace("SAMPLES", json.dumps(np.c_[SAMPLES, ground(*np.transpose(SAMPLES))].tolist()))
    checks = checks.replace("RADIUS", repr(POINT_RADIUS_M))
    result = browser_result(
        browser,
        tmp_path,
        before_first_draw(page.read_text(encoding="utf-8"), checks),
        "markers",
        budget_ms=8000,
        path=tmp_path / f"markers_{engine}.html",
        url=(tmp_path / f"markers_{engine}.html").as_uri()
        + ("?engine=three" if engine == "three" else ""),
    )
    assert "error" not in result, result
    assert result["engine"] == engine
    assert result["glError"] == 0 and result["note"]
    # Far off every sample is several pixels; at its own size each changed one pixel or none.
    assert min(result["licence"]) >= 12, result
    # Close up the marker is drawn at its own size.
    assert result["centre"] >= 0.9 * 21 * 21 and result["above"] == 0, result
