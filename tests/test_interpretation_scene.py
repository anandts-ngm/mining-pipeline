"""The licence's sealed runs drawn in one 3-D view, as the 2-D packages draw them."""

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.laboratory import passing_gate
from tests.helpers.scenes import record_doi_levels

EPSG = 32649
WEST, SOUTH = 683_000.0, 5_452_000.0


def _terrain(path: Path, *, size: int = 40, cell: float = 25.0) -> Path:
    import rasterio
    from rasterio.transform import from_origin

    x = np.arange(size) * cell
    elevation = (900.0 + 0.05 * x[None, :] + 0.02 * x[::-1, None]).astype("float32")
    with rasterio.open(
        path, "w", driver="GTiff", width=size, height=size, count=1, dtype="float32",
        crs=f"EPSG:{EPSG}", transform=from_origin(WEST, SOUTH + size * cell, cell, cell),
    ) as target:  # fmt: skip
        target.write(elevation, 1)
    return path


def _boundary(path: Path) -> Path:
    import geopandas as gpd
    from shapely.geometry import box

    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]},
        geometry=[box(WEST + 100, SOUTH + 100, WEST + 900, SOUTH + 900)],
        crs=f"EPSG:{EPSG}",
    ).to_file(path, driver="GPKG")
    return path


def _pxrf_run(folder: Path) -> Path:
    folder.mkdir()
    values = [5.0, 50.0, 500.0, None]
    pd.DataFrame(
        {
            "population": "field", "area": "Field", "sample_id": [f"S{i}" for i in range(4)],
            "easting": WEST + 200 + 100 * np.arange(4), "northing": SOUTH + 500.0,
            "instrument": "Bruker", "Cu_ppm": values,
            "Cu_raw": ["5", "50", "500", "<LOD"],
        }
    ).to_csv(folder / "pXRF_samples.csv", index=False)  # fmt: skip
    passing_gate(folder, "field", ["Cu"])
    return folder


def _spec(tmp_path: Path) -> Path:
    spec = tmp_path / "scene.json"
    spec.write_text(
        json.dumps(
            {
                "project": "Test licence",
                "epsg": EPSG,
                "terrain": str(_terrain(tmp_path / "dem.tif")),
                "boundary": str(_boundary(tmp_path / "licence.gpkg")),
                "areas": [{"name": "Block", "path": str(tmp_path / "licence.gpkg")}],
                "elements": ["Cu"],
                "margin_m": 50.0,
                "terrain_cells": 32,
                "standard_exceptions": {
                    "margin_m": "a small test licence",
                    "terrain_cells": "a small test terrain",
                    "elements": "the test samples hold Cu alone",
                },
            }
        ),
        encoding="utf-8",
    )
    return spec


def test_the_view_draws_the_package_terrain_and_samples_and_opens(tmp_path):
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products import color_ramps

    spec = _spec(tmp_path)
    # The terrain's source declares its vertical datum; the view records it in its frame.
    terrain = Path(json.loads(spec.read_text(encoding="utf-8"))["terrain"])
    Path(f"{terrain}.terrain-source.json").write_text(
        json.dumps({"vertical_datum": "EGM2008/EPSG:3855"}), encoding="utf-8"
    )
    facts = execute(spec, tmp_path / "out", pxrf_run=_pxrf_run(tmp_path / "pxrf"))
    page = tmp_path / "out" / facts["html"]
    assert page.name == "Test_licence_3D_View.html" and page.stat().st_size > 0
    assert facts["vertical_datum"] == "EGM2008"
    embedded = re.search(
        r'<script id="scene" type="application/json">(.*?)</script>',
        page.read_text(encoding="utf-8"),
        re.S,
    )
    assert embedded is not None
    assert json.loads(embedded.group(1))["frame"]["vertical_datum"] == "EGM2008"
    # The surface samples open hidden, one tick away; the ground is the terrain's grey relief
    # over the view's extent, with no image laid on it (the owner's decision of 9 December 2026).
    payload = json.loads(embedded.group(1))
    assert not any(record["visible_default"] for record in payload["textured"])
    assert "surfaces" not in payload and payload["terrain"]["nx"] > 1
    assert facts["colour_standard"] == color_ramps.STYLE_VERSION
    assert "drapes" not in facts["layers"] and "ground_images" not in facts["layers"]
    assert facts["layers"]["sample_layers"] == 1 and facts["layers"]["overlays"] == ["Sub-areas"]
    # The sub-areas are a dashed black line, however the packages colour them; the ground is drawn
    # at 30 % over what lies beneath it.
    (areas,) = payload["overlays"]
    assert areas["line_style"] == "dashed"
    assert {tuple(item["colour"]) for item in areas["classes"]} == {(0.0, 0.0, 0.0)}
    assert payload["ground_opacity_over_solids"] == 0.3 and "surface_opacity" not in payload
    stored = json.loads((tmp_path / "out" / "Scene_Facts.json").read_text(encoding="utf-8"))
    assert stored["runs"]["pxrf"] == "pxrf"
    browser = require_browser("opening the licence view")
    # A layer's image is let go when its row is unticked, whether it had arrived or was still
    # loading, so ticking it again starts a new load instead of waiting on the abandoned one.
    checks = (
        "(async()=>{const m=textured[0],key='textured:'+m.index;texturedVisible[m.toggle]=true;"
        "for(let k=0;k<200&&three?.state(key)!=='ready';k++){draw();await new Promise(r=>setTimeout(r,20));}"
        "texturedVisible[m.toggle]=false;draw();const before=three.pending();"
        "texturedVisible[m.toggle]=true;draw();const again=three.pending()-before;"
        "const out=document.createElement('pre');out.id='opened';out.textContent=JSON.stringify("
        "{title:document.title,groups:Object.keys(texturedGroups),textured:textured.length,"
        "terrain:!!TER,again});document.body.append(out);})();"
    )
    result = browser_result(
        browser, tmp_path, before_first_draw(page.read_text(encoding="utf-8"), checks), "opened"
    )
    assert result == {
        "title": "Test licence: 3-D view",
        "groups": ["Surface samples: Cu"],
        "textured": 1,
        "terrain": True,
        "again": 1,
    }


#: The satellite picture's scene covers 400 m square from (WEST + 300, SOUTH + 800), its first
#: four columns of 10 m cells holding no value: a point on its picture, one on its clear
#: columns and one on the ground beyond it, each inside the licence and 100 m from its edges.
PICTURE_WEST, PICTURE_NORTH = WEST + 300.0, SOUTH + 800.0
ON_PICTURE, ON_CLEAR, BEYOND_PICTURE = (
    (WEST + 500.0, SOUTH + 600.0),
    (WEST + 320.0, SOUTH + 600.0),
    (WEST + 800.0, SOUTH + 600.0),
)
#: Points 4 m and 1 m west and east of the edge between the picture's clear columns and its
#: first column holding a value, 340 m east of the licence's west edge: a block of its own
#: colour each side of the edge is the same at 1 m as at 4 m, where a picture blended between
#: its pixels grades over the 10 m between their centres.
ACROSS_EDGE = tuple((WEST + 340.0 + offset, SOUTH + 600.0) for offset in (-4.0, -1.0, 1.0, 4.0))

PICTURE_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try {
  const context=canvas.getContext('webgl2');
  const settle=async()=>{for(let k=0;k<200;k++){draw();if(three.pending()===0&&three.state('picture')!=='loading')break;await new Promise(r=>setTimeout(r,25));}};
  await settle();
  const tick=document.getElementById('pic-0'),grey=document.getElementById('pic-none'),legend=()=>document.getElementById('legend-layers')?.textContent??'';
  result.tick=tick?tick.checked:null;result.group=document.querySelector('#layers-ground>summary .title')?.textContent??null;
  result.choices=[...document.querySelectorAll('input[name="ground-picture"]')].map(radio=>radio.id);
  result.groupSwitch=!!document.querySelector('#layers-ground>summary input');
  result.state=three.state('picture');result.legend=legend().includes('Satellite image (Sentinel-2 natural colour)');
  // Looking straight down with the ground opaque, the colour drawn at a point of the ground.
  const pixel=(e,n)=>{const z=terrainZ(e,n);camera.frame([e-O[0],n-O[1],(z-O[2])*vexag],12);draw();
   const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   const p=project(e,n,z),x=Math.round(p.x),y=canvas.height-1-Math.round(p.y),i=4*(y*canvas.width+x);return [data[i],data[i+1],data[i+2]];};
  showGround=showFloor=false;camera.orient(0,0);
  result.on=pixel(__ON__);result.clear=pixel(__CLEAR__);result.beyond=pixel(__BEYOND__);
  result.edge=[__EDGE__].map(([e,n])=>pixel(e,n));
  // Grey relief chosen: the picture is let go and the ground is the grey relief.
  if(grey){grey.click();await settle();}result.greyChosen=!!grey?.checked&&!tick?.checked;
  result.hiddenState=three.state('picture');result.hidden=pixel(__ON__);result.hiddenLegend=legend().includes('Satellite image (Sentinel-2 natural colour)');
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='picture-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""


def _picture_checks() -> str:
    def place(point: tuple[float, float]) -> str:
        return f"{point[0]:.1f},{point[1]:.1f}"

    return (
        PICTURE_CHECKS.replace("__ON__", place(ON_PICTURE))
        .replace("__CLEAR__", place(ON_CLEAR))
        .replace("__BEYOND__", place(BEYOND_PICTURE))
        .replace("__EDGE__", ",".join(f"[{place(point)}]" for point in ACROSS_EDGE))
    )


def _opened_with_picture(tmp_path: Path, facts: dict) -> dict:
    page = tmp_path / "out" / facts["html"]
    browser = require_browser("the satellite picture on the view's ground")
    path = page.with_name("picture.html")
    result = browser_result(
        browser,
        tmp_path,
        before_first_draw(page.read_text(encoding="utf-8"), _picture_checks()),
        "picture-result",
        budget_ms=6000,
        path=path,
        url=path.as_uri(),
    )
    assert "error" not in result, result
    assert result["glError"] == 0
    return result


def test_a_satellite_run_lays_its_natural_colour_on_the_ground_shown_at_opening(tmp_path):
    """Given a satellite run, the view lays the natural colour of its clearest scene on the
    ground as a picture, not data, on the scene's own cells, and opens with it shown under
    Ground: the ground is the picture's colour on it, each pixel a block close up, grey beyond it
    and where it holds no value, and grey everywhere once its tick is off (the owner's decisions
    of 11 December 2026)."""

    import base64
    import io

    from PIL import Image

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products.satellite_background import natural_rgba
    from tests.helpers.natural_colour import CLEAR, REFLECTANCE, satellite_run

    satellite = satellite_run(tmp_path / "satellite", west=PICTURE_WEST, north=PICTURE_NORTH)
    facts = execute(_spec(tmp_path), tmp_path / "out", satellite_run=satellite)
    payload = read_scene_payload(tmp_path / "out" / facts["html"])
    (picture,) = payload["surfaces"]
    assert picture["name"] == "Sentinel-2 natural colour, 2025-10-11"
    assert picture["category"] == "ground" and picture["image_kind"] == "picture"
    assert picture["role"] == "optical_context" and picture["visible_default"] is True
    assert picture["run_id"] == "satellite" and picture["selection"]["scene"] == CLEAR
    assert "not data" in picture["legend"]["note"]
    assert picture["attribution"] == "Contains modified Copernicus Sentinel data 2025"
    # On the scene's own 10 m cells over its whole extent, the natural colour unfaded, clear in
    # the columns that hold no value.
    assert picture["extent"] == [
        PICTURE_WEST,
        PICTURE_NORTH - 400.0,
        PICTURE_WEST + 400.0,
        PICTURE_NORTH,
    ]
    assert picture["pixels"] == [40, 40] and picture["cell_m"] == [10.0, 10.0]
    encoded = picture["image"].split(",", 1)[1]
    image = np.asarray(Image.open(io.BytesIO(base64.b64decode(encoded))).convert("RGBA"))
    natural = natural_rgba(np.asarray(REFLECTANCE)[:, None, None])[0, 0]
    assert (image[:, :4, 3] == 0).all() and (image[:, 4:] == natural).all()
    # A node of the scene, kind raster, never a body or a measurement.
    (node,) = [node for node in payload["nodes"] if node["display"]["collection"] == "surfaces"]
    assert node["kind"] == "raster" and node["role"] == "optical_context"
    # The facts and the notes say what it is, of which scene and run, and that it is no data.
    assert facts["runs"]["satellite"] == "satellite"
    assert facts["layers"]["ground_image"] == picture["name"]
    record = facts["satellite_image"]
    assert record["scene"] == CLEAR and record["acquired"] == "2025-10-11"
    assert record["shown_at_opening"] is True and record["run_id"] == "satellite"
    notes = payload["scene_notes"]
    assert (
        notes[0].startswith("Ground: dem.tif") and "with the satellite image laid on it" in notes[0]
    )
    assert notes[1].startswith(
        f"Satellite image: the Sentinel-2 natural colour of 2025-10-11, scene {CLEAR} of run satellite"
    )
    assert "not data" in notes[1] and notes[2] == "Contains modified Copernicus Sentinel data 2025."
    result = _opened_with_picture(tmp_path, facts)
    assert result["tick"] is True and result["group"] == "Ground" and result["legend"] is True
    assert result["state"] == "ready"
    # One choice of the ground's image at a time, and without magnetics runs no magnetic one:
    # the satellite picture or the grey relief.
    assert result["choices"] == ["pic-0", "pic-none"] and result["groupSwitch"] is False
    assert facts["magnetic_ground_images"] is None
    assert facts["layers"]["magnetic_ground_images"] == []
    # On the picture the ground takes its colour, lit by the gentle slope within a few levels;
    # where it holds no value and beyond it the ground is the grey relief, as it is everywhere
    # once the picture is hidden.
    assert result["on"] == pytest.approx(natural[:3].tolist(), abs=6)
    assert result["clear"] == pytest.approx(result["hidden"], abs=3)
    assert result["beyond"] == pytest.approx(result["hidden"], abs=3)
    assert max(result["hidden"]) - min(result["hidden"]) < 25
    assert (
        abs(result["on"][0] - result["hidden"][0]) + abs(result["on"][2] - result["hidden"][2]) > 30
    )
    assert result["hiddenState"] == "idle" and result["hiddenLegend"] is False
    assert result["greyChosen"] is True
    # Close up each of its pixels is a block of its own colour, as every image in the view is
    # (the owner's decision of 11 December 2026): across the edge of its clear columns the
    # ground steps from the grey to the picture's colour, the same 1 m from the edge as 4 m.
    far_grey, near_grey, near_picture, far_picture = (
        np.asarray(colour, dtype=float) for colour in result["edge"]
    )
    step = np.abs(far_picture - far_grey).sum()
    assert step > 30
    assert np.abs(near_grey - far_grey).sum() < 0.1 * step
    assert np.abs(near_picture - far_picture).sum() < 0.1 * step
    assert near_picture.tolist() == pytest.approx(result["on"], abs=6)


def test_the_view_opens_on_grey_relief_where_its_satellite_image_is_set_off(tmp_path):
    """``satellite_image_shown`` off: the picture is laid on the ground, one tick away, and the
    page opens on the grey relief."""

    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from tests.helpers.natural_colour import satellite_run

    spec = _spec(tmp_path)
    declared = json.loads(spec.read_text(encoding="utf-8"))
    declared["satellite_image_shown"] = False
    declared["standard_exceptions"]["satellite_image_shown"] = "a licence that opens on relief"
    spec.write_text(json.dumps(declared), encoding="utf-8")
    satellite = satellite_run(tmp_path / "satellite", west=PICTURE_WEST, north=PICTURE_NORTH)
    facts = execute(spec, tmp_path / "out", satellite_run=satellite)
    assert facts["satellite_image"]["shown_at_opening"] is False
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload

    (picture,) = read_scene_payload(tmp_path / "out" / facts["html"])["surfaces"]
    assert picture["visible_default"] is False
    result = _opened_with_picture(tmp_path, facts)
    assert result["tick"] is False and result["state"] == "idle" and result["legend"] is False
    assert result["on"] == pytest.approx(result["beyond"], abs=3)


def test_a_satellite_run_without_natural_colour_over_the_view_leaves_the_ground_grey(tmp_path):
    """A satellite run with no Sentinel-2 natural colour, or whose scene does not reach the view,
    lays nothing on the ground: the view is drawn as without one, and says so."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from tests.helpers.natural_colour import satellite_run

    emit = tmp_path / "emit"
    emit.mkdir()
    (emit / "Satellite_Layer_Styles.json").write_text('{"layers": []}', encoding="utf-8")
    away = satellite_run(tmp_path / "away", west=WEST + 50_000.0, north=SOUTH + 50_000.0)
    spec = _spec(tmp_path)
    for index, run in enumerate((emit, away)):
        facts = execute(spec, tmp_path / f"out-{index}", satellite_run=run)
        payload = read_scene_payload(tmp_path / f"out-{index}" / facts["html"])
        assert "surfaces" not in payload
        assert facts["satellite_image"] is None and facts["layers"]["ground_image"] is None
        assert facts["runs"]["satellite"] == run.name
        assert "with no image laid on it" in payload["scene_notes"][0]
        assert not any(note.startswith("Satellite image") for note in payload["scene_notes"])


#: A gridded magnetics run's licence field: a merged field of 20 m cells over the middle of the
#: test licence, 30 by 30, whose north-west 5 by 5 cells the run marked inferred and wrote a
#: million nT into, which would set the stretch were they drawn.
MAGNETIC_WEST, MAGNETIC_NORTH, MAGNETIC_CELL, MAGNETIC_CELLS = WEST + 200.0, SOUTH + 800.0, 20.0, 30
MAGNETIC_INFERRED = 1.0e6


def _magnetic_field() -> dict[str, np.ndarray]:
    rows, columns = np.mgrid[0:MAGNETIC_CELLS, 0:MAGNETIC_CELLS].astype(float)
    residual = 40.0 * np.sin(columns / 4.0) - 3.0 * rows
    return {
        "residual_tmi": residual,
        "reduced_to_pole": 1.2 * residual + 5.0,
        "tilt_derivative": np.degrees(np.arctan(np.cos(rows / 3.0) * 2.0)),
        "analytic_signal": np.abs(residual) / 50.0,
    }


def _gridded_magnetics_run(folder: Path, run_id: str) -> Path:
    """A ``magnetics.process`` run that gridded a merged field (:func:`_magnetic_field`), its
    inferred cells marked and holding :data:`MAGNETIC_INFERRED`, reduced to the pole at 65
    degrees."""

    from rasterio.transform import from_origin

    from mining_pipeline.products import magnetic_maps
    from tests.helpers.rasters import write_raster

    folder.mkdir(parents=True)
    transform = from_origin(MAGNETIC_WEST, MAGNETIC_NORTH, MAGNETIC_CELL, MAGNETIC_CELL)
    tags = {
        "merged_prediction_surface": "terrain-draped",
        "merged_prediction_clearance_m": "40",
        "merged_inferred_beyond_m": "100",
        "merged_inferred_marked_area_ha": "1",
        "merged_area_ha": "36",
    }
    for name, values in _magnetic_field().items():
        written = values.copy()
        written[:5, :5] = MAGNETIC_INFERRED
        write_raster(
            folder / f"MAG_Phase11_Magnetic_{magnetic_maps.MERGED_TAG}_{name}_v01.tif",
            written.astype("float32"), crs=f"EPSG:{EPSG}", transform=transform, nodata=-9999.0,
            tags=tags,
        )  # fmt: skip
    mask = np.zeros((MAGNETIC_CELLS, MAGNETIC_CELLS), dtype="uint8")
    mask[:5, :5] = 1
    path, _ = magnetic_maps.merged_support_paths(folder, "MAG")
    write_raster(path, mask, crs=f"EPSG:{EPSG}", transform=transform, nodata=0)
    (folder / "Operation_Facts.json").write_text(json.dumps({"operation": "magnetics.process"}))
    (folder / "MAG_Phase11_Magnetic_Campaign_Manifest_v01.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "metrics": {"merged_rtp_inclination_deg": 65.0, "merged_bins_ground": 10},
                "checks": {"rtp_assumption_supported": True},
            }
        )
    )
    return folder


MAGNETIC_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try {
  const context=canvas.getContext('webgl2');
  const settle=async()=>{for(let k=0;k<200;k++){draw();if(three.pending()===0&&three.state('picture:0')!=='loading'&&[1,2,3].every(k=>three.state(`picture:${k}`)!=='loading'))break;await new Promise(r=>setTimeout(r,25));}};
  const legend=()=>document.getElementById('legend-layers')?.textContent??'';
  const chosen=()=>[...document.querySelectorAll('input[name="ground-picture"]')].filter(radio=>radio.checked).map(radio=>radio.id);
  const grids=()=>[...document.querySelectorAll('input[data-pic-grid]')].filter(tick=>tick.checked).map(tick=>tick.id);
  const tick=(id,on)=>{const box=document.getElementById(id);box.checked=on;box.dispatchEvent(new Event('change'));};
  const slide=(k,value)=>{const input=document.querySelector(`input[data-pic-alpha="${k}"]`);input.value=String(value);input.dispatchEvent(new Event('input'));};
  await settle();
  result.choices=[...document.querySelectorAll('input[name="ground-picture"], input[data-pic-grid]')].map(input=>[input.id,input.type,input.parentElement.textContent.trim()]);
  result.opened={chosen:chosen(),grids:grids(),states:[0,1,2,3].map(k=>three.state(`picture:${k}`)),
   sliders:[1,2,3].map(k=>!document.getElementById(`pic-alpha-${k}`).hidden),opacity:+document.querySelector('input[data-pic-alpha="2"]').value,
   legend:legend().includes('Reduced to the pole (nT)')&&legend().includes('Satellite image (Sentinel-2 natural colour)'),mixed:legend().includes('Drawn at 60% opacity over the ground')};
  const pixel=(e,n)=>{const z=terrainZ(e,n);camera.frame([e-O[0],n-O[1],(z-O[2])*vexag],12);draw();
   const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   const p=project(e,n,z),x=Math.round(p.x),y=canvas.height-1-Math.round(p.y),i=4*(y*canvas.width+x);return [data[i],data[i+1],data[i+2]];};
  showGround=showFloor=false;camera.orient(0,0);
  result.atOpening=pixel(__CELL__);
  // The reduction to the pole at full opacity: its own colour, the legend saying nothing of mixing.
  slide(2,1);await settle();result.rtpFull={cell:pixel(__CELL__),mixed:legend().includes('opacity over the ground')};
  // Hidden, the satellite picture alone; the residual field shown over it instead, at full
  // opacity, and beyond its measured cells the picture beneath.
  tick('pic-2',false);await settle();result.satellite={cell:pixel(__CELL__),inferred:pixel(__INFERRED__),state:three.state('picture:2'),slider:!document.getElementById('pic-alpha-2').hidden};
  tick('pic-1',true);slide(1,1);await settle();
  result.residual={grids:grids(),state:three.state('picture:1'),cell:pixel(__CELL__),inferred:pixel(__INFERRED__),
   legend:legend().includes('Residual total magnetic intensity (nT)'),satellite:legend().includes('Satellite image (Sentinel-2 natural colour)'),
   note:legend().includes('Taken from the equivalent-source model on the terrain draped 40 m above the smoothed DEM.')};
  // Two grids shown: the later in the list over the earlier.
  tick('pic-3',true);slide(3,1);await settle();
  result.tilt={grids:grids(),state:three.state('picture:3'),cell:pixel(__CELL__)};
  tick('pic-1',false);tick('pic-3',false);document.getElementById('pic-none').click();await settle();
  result.none={chosen:chosen(),grids:grids(),states:[0,1,2,3].map(k=>three.state(`picture:${k}`)),cell:pixel(__CELL__),legend:legend().includes('Tilt derivative (degrees)')};
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='magnetic-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""


def test_the_view_lays_the_magnetic_grids_over_the_ground_picture_as_the_package_draws_them(
    tmp_path,
):
    """Given magnetics runs, the view offers the residual field, its reduction to the pole and the
    tilt derivative of the first run that gridded a field, each laid over the satellite picture or
    the grey relief by its own tick at its own opacity, and opens with the satellite picture and
    the reduction to the pole over it at 60% (the owner's decision of 17 December 2026; from 14
    December one image lay on the ground at a time). Each is the run's licence field as the magnetics
    package's licence sheet reads it, its inferred cells blank, coloured on that sheet's colour
    scale cell by cell, with that sheet's notes; the analytic signal the run also made is not
    offered, and a later run's grids are named as not drawn."""

    import base64
    import io

    from PIL import Image

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products import color_ramps, magnetic_grids
    from mining_pipeline.products.magnetic_fields import licence_grid
    from mining_pipeline.products.magnetics_run import read_run
    from tests.helpers.natural_colour import satellite_run

    first = _gridded_magnetics_run(tmp_path / "mag-first", "mag-first")
    second = _gridded_magnetics_run(tmp_path / "mag-second", "mag-second")
    inverted = _magnetics_run(tmp_path / "mag-inverted", ["block_North"], {})
    satellite = satellite_run(tmp_path / "satellite", west=PICTURE_WEST, north=PICTURE_NORTH)
    facts = execute(
        _spec(tmp_path), tmp_path / "out", satellite_run=satellite,
        magnetics_runs=[inverted, first, second],
    )  # fmt: skip
    payload = read_scene_payload(tmp_path / "out" / facts["html"])
    satellite_picture, *magnetic = payload["surfaces"]
    assert satellite_picture["visible_default"] is True
    assert [picture["name"] for picture in magnetic] == [
        "Residual total magnetic intensity (nT)",
        "Reduced to the pole (nT)",
        "Tilt derivative (degrees)",
    ]
    field = _magnetic_field()
    run = read_run(first, EPSG)
    for picture in magnetic:
        name = picture["quantity"]
        assert picture["category"] == "ground" and picture["image_kind"] == "surface"
        assert picture["role"] == "derived" and "visible_default" not in picture
        assert (
            picture["run_id"] == "mag-first" and picture["survey"] == "Merged UAV and walking field"
        )
        assert picture["grid"] == f"MAG_Phase11_Magnetic_Merged_{name}_v01.tif"
        # The package's licence sheet's scale, over the measured cells alone: the inferred
        # cells' million nT do not reach it.
        sheet = licence_grid(run, name)
        measured = field[name].astype("float32").astype(float)
        measured[:5, :5] = np.nan
        scale = magnetic_grids.scale(name, measured)
        assert sheet.scale == scale
        assert (picture["legend"]["minimum"], picture["legend"]["maximum"]) == (
            pytest.approx(scale.minimum),
            pytest.approx(scale.maximum),
        )
        assert picture["legend"]["normalization"] == scale.normalization
        assert picture["legend"]["palette"] == color_ramps.PALETTE_NAMES[scale.palette]
        assert scale.maximum < 1000.0
        assert picture["notes"] == [note for note in sheet.notes if note]
        # One pixel a cell, the cells' own colours on that scale, the inferred cells clear.
        assert picture["extent"] == [
            MAGNETIC_WEST,
            MAGNETIC_NORTH - MAGNETIC_CELLS * MAGNETIC_CELL,
            MAGNETIC_WEST + MAGNETIC_CELLS * MAGNETIC_CELL,
            MAGNETIC_NORTH,
        ]
        assert picture["pixels"] == [MAGNETIC_CELLS, MAGNETIC_CELLS]
        assert picture["cell_m"] == [MAGNETIC_CELL, MAGNETIC_CELL]
        encoded = picture["image"].split(",", 1)[1]
        image = np.asarray(Image.open(io.BytesIO(base64.b64decode(encoded))).convert("RGBA"))
        assert (image == color_ramps.colourize(measured, scale)).all()
        assert (image[:5, :5, 3] == 0).all() and (image[5:, 5:, 3] == 255).all()
    notes = magnetic[0]["notes"]
    assert (
        notes[0]
        == "Taken from the equivalent-source model on the terrain draped 40 m above the smoothed DEM."
    )
    assert notes[1].startswith("Cells more than 100 m from any reading (1 ha of 36 ha)")
    assert magnetic[1]["notes"][-1].startswith(
        "Reduced to the pole at the IGRF-14 inclination of 65.0"
    )
    # A scene node of kind raster, derived, never a measurement or a body.
    nodes = [node for node in payload["nodes"] if node["display"]["collection"] == "surfaces"]
    assert [node["role"] for node in nodes] == ["optical_context", "derived", "derived", "derived"]
    assert facts["magnetic_ground_images"] == {
        "run_id": "mag-first",
        "field": "merged",
        "survey": "Merged UAV and walking field",
        "grids": {name: f"MAG_Phase11_Magnetic_Merged_{name}_v01.tif" for name in
                  ("residual_tmi", "reduced_to_pole", "tilt_derivative")},
        "not_drawn": ["mag-second"],
    }  # fmt: skip
    scene_notes = payload["scene_notes"]
    assert (
        "and over it the magnetic grids the reader shows, each at its own opacity" in scene_notes[0]
    )
    assert any(
        note.startswith("Magnetic grids under Ground: those of run mag-first")
        for note in scene_notes
    )
    assert any(note.endswith("gridded a field being drawn: mag-second.") for note in scene_notes)
    # In the page: the satellite picture or the grey relief, one at a time, and a tick and an
    # opacity for each grid, the reduction to the pole over the picture at 60% at opening.
    centre = (MAGNETIC_WEST + 310.0, MAGNETIC_NORTH - 310.0)
    corner = (MAGNETIC_WEST + 30.0, MAGNETIC_NORTH - 30.0)
    checks = MAGNETIC_CHECKS.replace("__CELL__", f"{centre[0]:.1f},{centre[1]:.1f}").replace(
        "__INFERRED__", f"{corner[0]:.1f},{corner[1]:.1f}"
    )
    page = tmp_path / "out" / facts["html"]
    browser = require_browser("the magnetic grids on the view's ground")
    path = page.with_name("magnetic.html")
    result = browser_result(
        browser, tmp_path, before_first_draw(page.read_text(encoding="utf-8"), checks),
        "magnetic-result", budget_ms=8000, path=path, url=path.as_uri(),
    )  # fmt: skip
    assert "error" not in result, result
    assert result["glError"] == 0
    assert [(choice, kind) for choice, kind, _ in result["choices"]] == [
        ("pic-0", "radio"), ("pic-none", "radio"),
        ("pic-1", "checkbox"), ("pic-2", "checkbox"), ("pic-3", "checkbox"),
    ]  # fmt: skip
    labels = [" ".join(label.split()) for _, _, label in result["choices"]]
    assert labels[1:] == [
        "Grey relief",
        "Residual total magnetic intensity (nT) Merged UAV and walking field",
        "Reduced to the pole (nT) Merged UAV and walking field",
        "Tilt derivative (degrees) Merged UAV and walking field",
    ]
    opened = result["opened"]
    assert opened["chosen"] == ["pic-0"] and opened["grids"] == ["pic-2"], opened
    assert opened["states"] == ["ready", "idle", "ready", "idle"], opened
    assert opened["sliders"] == [False, True, False] and opened["opacity"] == 0.6, opened
    assert opened["legend"] and opened["mixed"], opened

    def expected(name):
        measured = field[name].astype("float32").astype(float)
        measured[:5, :5] = np.nan
        return color_ramps.colourize(measured, magnetic_grids.scale(name, measured))[15, 15, :3]

    # Each grid at full opacity in its own colour on the package's scale (the gentle slope lights
    # it within a few levels); at 60% the mix of that colour with the picture beneath.
    satellite_only = np.array(result["satellite"]["cell"], float)
    rtp = np.array(result["rtpFull"]["cell"], float)
    assert rtp == pytest.approx(expected("reduced_to_pole").tolist(), abs=8)
    assert not result["rtpFull"]["mixed"]
    assert result["atOpening"] == pytest.approx((0.4 * satellite_only + 0.6 * rtp).tolist(), abs=6)
    assert result["atOpening"] != pytest.approx(rtp.tolist(), abs=8)
    assert result["atOpening"] != pytest.approx(satellite_only.tolist(), abs=8)
    # Hidden, a grid lets its image go and hides its opacity.
    assert result["satellite"]["state"] == "idle" and not result["satellite"]["slider"]
    residual = result["residual"]
    assert residual["grids"] == ["pic-1"] and residual["state"] == "ready"
    assert residual["legend"] and residual["satellite"] and residual["note"]
    assert residual["cell"] == pytest.approx(expected("residual_tmi").tolist(), abs=8)
    # Where the run marked a cell inferred, the picture beneath shows.
    assert residual["inferred"] == pytest.approx(result["satellite"]["inferred"], abs=3)
    # The tilt derivative, shown after the residual field, lies over it.
    assert result["tilt"]["grids"] == ["pic-1", "pic-3"] and result["tilt"]["state"] == "ready"
    assert result["tilt"]["cell"] == pytest.approx(expected("tilt_derivative").tolist(), abs=8)
    assert result["tilt"]["cell"] != pytest.approx(residual["cell"], abs=3)
    none = result["none"]
    assert (
        none["chosen"] == ["pic-none"] and none["grids"] == [] and set(none["states"]) == {"idle"}
    )
    assert max(none["cell"]) - min(none["cell"]) < 25
    assert not none["legend"]


def _stepped_line(chargeable: float = 20.0):
    """A 2.5-D line's model of 10 m cells, ten along and ten deep from its ground at 1000 m, each
    cell's chargeability its number (1 + column + 10 x row) and its resistivity ten times that;
    its depth of investigation, judged on both indices, steps from 40 m deep in the western five
    columns to 60 m in the eastern five; its run's chargeable threshold ``chargeable`` mV/V."""

    along, depth = np.meshgrid(np.arange(5.0, 100.0, 10.0), np.arange(5.0, 100.0, 10.0))
    along, depth = along.ravel(), depth.ravel()
    number = 1.0 + along // 10 + 10 * (depth // 10)
    inside = depth < np.where(along < 50.0, 40.0, 60.0)
    cells = pd.DataFrame(
        {
            "along_m": along,
            "elevation_m": 1000.0 - depth,
            "depth_m": depth,
            "cell_m": 10.0,
            "chargeability_mv_v": number,
            "resistivity_ohm_m": 10.0 * number,
            "doi_index": np.where(inside, 0.1, 0.6),
            "doi_dc_index": np.where(inside, 0.1, 0.6),
        }
    )
    stations = pd.DataFrame(
        {"station_m": [5.0, 95.0], "easting": [WEST + 5, WEST + 95], "northing": [SOUTH] * 2}
    )
    return SimpleNamespace(
        line_id="L1", run_id="run-l1", cells=cells, electrode_from=5.0, electrode_to=95.0,
        stations=stations, bounds=None, doi_threshold=0.4, chargeable_mv_v=chargeable,
    )  # fmt: skip


def _decoded(uri: str) -> np.ndarray:
    import base64
    import io

    from PIL import Image

    return np.asarray(Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1]))))


def test_a_section_is_drawn_as_the_ip_package_draws_its_line():
    """A hung section is the IP package's drawing of its line (the owner's decision of 14
    December 2026): each pixel of its image is a pixel of ``line_section``'s 2.5 m display grid,
    interpolated between the model's cell centres, on the fixed scale its quantity's shells are
    coloured on or on the line's own stretch beside it, in full colour above and below the depth
    of investigation alike; the rows run from the highest the drawing holds down to the package's
    window (``doi_window``). The image holds no line: the depth of investigation and the contour
    are lines of their own. Each has its legend, which says how it is drawn in the package's own
    words; the chargeability curtain opens shown and the resistivity one, hung in the same place,
    opens hidden as context (the owner's decision of 10 December 2026)."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.ip_section_display import (
        BELOW_DOI_WORDS,
        CONTOUR_WORDS,
        DOI_RULE_WORDS,
        INTERPOLATED_WORDS,
        crop,
        doi_window,
        line_section,
    )
    from mining_pipeline.products.licence_scene import UNMODELLED_WORDS, section_layers

    line = _stepped_line()
    section = line_section(line)
    # The view's ground stands 30 m above the inversion's surface: the section hangs from it.
    layers = section_layers(line, section, lambda e, n: np.full(np.shape(e), 1030.0), visible=True)
    assert [layer["group"] for layer in layers] == [
        "IP sections: chargeability",
        "IP sections: resistivity",
    ]
    assert [layer["visible_default"] for layer in layers] == [True, False]
    assert layers[0]["extent_m"][5] == pytest.approx(1030.0)
    shown = crop(section, *doi_window(section))
    for layer, name in zip(layers, ("chargeability", "resistivity"), strict=True):
        image, stretched = _decoded(layer["image"]), _decoded(layer["stretch_image"])
        values = np.asarray(shown.fields[name], float)
        rows = int(np.flatnonzero(np.isfinite(values).any(axis=1)).max()) + 1
        values = values[:rows][::-1]
        assert image.shape[:2] == stretched.shape[:2] == values.shape
        fixed = color_ramps.shell_scale_rgba(values, name, layer["legend"]["units"])
        own = color_ramps.colourize(values, section.scales[name])
        assert np.array_equal(image, fixed) and np.array_equal(stretched, own)
        # Full colour wherever the model is drawn, below the depth of investigation too.
        assert (image[np.isfinite(values)][:, 3] == 255).all()
        assert (stretched[np.isfinite(values)][:, 3] == 255).all()
        assert not {"beyond_doi", "doi_line"} & set(layer)
    legend = layers[0]["legend"]
    assert (legend["scale"], legend["minimum"], legend["maximum"], legend["normalization"]) == (
        "chargeability",
        1.0,
        100.0,
        "log",
    )
    assert legend["colours"] == color_ramps.shell_scale_legend("chargeability")["colours"]
    words = (
        f"{INTERPOLATED_WORDS[0].upper()}{INTERPOLATED_WORDS[1:]}. {BELOW_DOI_WORDS}. "
        f"Depth of investigation: {DOI_RULE_WORDS}."
    )
    assert legend["note"] == (
        f"On the fixed scale its quantity's shells are drawn on (run-l1). {words} "
        f"Dashed contour: {CONTOUR_WORDS}. {UNMODELLED_WORDS}"
    )
    assert layers[1]["legend"]["note"] == (
        f"On the fixed scale its quantity's shells are drawn on (run-l1). {words} "
        f"{UNMODELLED_WORDS}"
    )
    assert layers[1]["legend"]["scale"] == "resistivity"
    own = layers[0]["stretch_legend"]
    assert (own["minimum"], own["maximum"]) == (
        section.scales["chargeability"].minimum,
        section.scales["chargeability"].maximum,
    )
    assert own["note"] == (
        f"Each line on its own 2nd-98th percentile stretch (run-l1). {words} "
        f"Dashed contour: {CONTOUR_WORDS}. {UNMODELLED_WORDS}"
    )


def test_a_section_s_depth_of_investigation_is_the_ip_package_s_line():
    """A section's depth of investigation is the line the IP package draws (``section.doi``):
    the base of the deepest cell inside it at each electrode, run through the median of the
    stations within 100 m either side. Here the two stations, 90 m apart, judge it 40 m and 60 m
    deep, so the package draws it 50 m deep all along, not stepping with the cells. Hung from a
    sloping ground, the line stays 50 m below that ground at every point, as the curtain's
    pixels do, and spans the drawing's columns; each quantity has its own."""

    from mining_pipeline.products.ip_section_display import line_section
    from mining_pipeline.products.licence_scene import LINE_TOLERANCE_M, section_layers

    line = _stepped_line()
    section = line_section(line)
    assert np.allclose(section.ground - section.doi["chargeability"], 50.0)

    def ground(e, n):
        return 1010.0 + 0.2 * (np.asarray(e, float) - WEST)

    layers = section_layers(line, section, ground, visible=True)
    for layer, name in zip(layers, ("chargeability", "resistivity"), strict=True):
        (path,) = layer["doi_paths"]
        east, north, elevation = np.asarray(path, float).T
        assert np.allclose(north, SOUTH)
        assert east.min() == pytest.approx(WEST + section.x[0])
        assert east.max() == pytest.approx(WEST + section.x[-1])
        along = east - WEST
        depth_below_ground = ground(east, north) - elevation
        package = np.interp(along, section.x, section.ground - section.doi[name])
        assert np.abs(depth_below_ground - package).max() <= LINE_TOLERANCE_M
        assert np.abs(depth_below_ground - 50.0).max() <= LINE_TOLERANCE_M
    # A line whose every cell lies inside its depth of investigation reaches the model's foot.
    line.cells["doi_index"] = line.cells["doi_dc_index"] = 0.1
    deep = section_layers(line, line_section(line), ground, visible=True)
    (path,) = deep[0]["doi_paths"]
    east, north, elevation = np.asarray(path, float).T
    assert np.abs(ground(east, north) - elevation - 100.0).max() <= LINE_TOLERANCE_M


def test_a_section_s_contour_is_drawn_exactly_where_the_ip_package_draws_one():
    """The chargeability curtain carries the IP package's dashed contour at its run's chargeable
    threshold, where the package draws one (``section_panel.marks``) and nowhere else. The
    chargeability here rises by 1 mV/V a column eastward and by 10 mV/V a cell downward, so
    between the cell centres its 20 mV/V contour is the straight line from 24 m deep at the
    first column's centre to 15 m deep at the last's; a threshold above every value inside the
    depth of investigation draws none, and the resistivity curtain never carries one."""

    from mining_pipeline.products import section_panel
    from mining_pipeline.products.ip_section_display import line_section
    from mining_pipeline.products.licence_scene import LINE_TOLERANCE_M, section_layers

    def ground(e, n):
        return np.full(np.shape(e), 1030.0)

    for threshold, drawn in ((20.0, True), (80.0, False)):
        line = _stepped_line(chargeable=threshold)
        section = line_section(line)
        package = section_panel.marks(section_panel.of_section(section, "chargeability"))
        assert package[0].contour is drawn
        charge, resistivity = section_layers(line, section, ground, visible=True)
        assert "threshold_paths" not in resistivity
        assert bool(charge["threshold_paths"]) is drawn
        for path in charge["threshold_paths"]:
            east, north, elevation = np.asarray(path, float).T
            along = east - WEST
            depth = 1030.0 - elevation
            assert np.abs(depth - (24.0 - (along - 5.0) / 10.0)).max() <= LINE_TOLERANCE_M
            assert along.min() == pytest.approx(5.0) and along.max() == pytest.approx(95.0)


def test_a_curtain_meets_the_ground_where_the_model_s_cells_stop_short_of_it():
    """The model's cells follow the terrain in 10 m steps, its surface 6 m above their tops:
    the curtain's top rows, hung from the ground, take each column's uppermost cell, with no
    gap under the ground."""

    from mining_pipeline.products.ip_section_display import line_section
    from mining_pipeline.products.licence_scene import section_layers

    along, depth = np.meshgrid(np.arange(5.0, 100.0, 10.0), np.arange(11.0, 60.0, 10.0))
    along, depth = along.ravel(), depth.ravel()
    cells = pd.DataFrame(
        {
            "along_m": along,
            "elevation_m": 1006.0 - depth,
            "depth_m": depth,
            "cell_m": 10.0,
            "chargeability_mv_v": along / 10.0 + depth / 100.0,
            "resistivity_ohm_m": 100.0 + along,
            "doi_index": 0.1,
            "doi_dc_index": 0.1,
        }
    )
    stations = pd.DataFrame(
        {"station_m": [5.0, 95.0], "easting": [WEST + 5, WEST + 95], "northing": [SOUTH] * 2}
    )
    line = SimpleNamespace(
        line_id="L1", run_id="run-l1", cells=cells, electrode_from=5.0, electrode_to=95.0,
        stations=stations, bounds=None, doi_threshold=0.4, chargeable_mv_v=5.0,
    )  # fmt: skip
    section = line_section(line)
    assert np.allclose(section.ground, 1006.0)
    layers = section_layers(line, section, lambda e, n: np.full(np.shape(e), 1006.0), visible=True)
    for layer in layers:
        image = _decoded(layer["image"])
        # The rows over the model's top, from the ground down to 6 m, are drawn opaque.
        assert (image[:3, :-1, 3] == 255).all()


def test_a_curtain_hangs_to_the_ip_package_s_window_below_its_depth_of_investigation():
    """A curtain spans the rows the IP package draws the line over (``doi_window``): down to a
    tenth of the depth from the ground (1000 m) to its deepest depth of investigation (50 m deep,
    950 m) below it, at 945 m, to the display row holding that; its frame's foot is there, hung
    as the curtain is, and its top the ground it hangs from."""

    from mining_pipeline.products.ip_section_display import (
        DISPLAY_STEP_M,
        crop,
        doi_window,
        line_section,
    )
    from mining_pipeline.products.licence_scene import section_layers

    line = _stepped_line()
    section = line_section(line)
    low, _ = doi_window(section)
    assert low == pytest.approx(950.0 - 0.1 * (1000.0 - 950.0))
    foot = float(crop(section, *doi_window(section)).z[0]) - DISPLAY_STEP_M / 2
    assert low - 2 * DISPLAY_STEP_M < foot <= low
    for layer in section_layers(
        line, section, lambda e, n: np.full(np.shape(e), 1030.0), visible=True
    ):
        assert layer["frame"]["foot"] == pytest.approx([foot + 30.0] * len(layer["frame"]["foot"]))
        assert {point[2] for point in layer["frame"]["top"]} == {1030.0}
        assert layer["extent_m"][2] == pytest.approx(foot + 30.0)


def test_samples_and_log_channels_follow_the_packages():
    from mining_pipeline.engine.workflows.interpretation_scene import _core_pxrf_channel
    from mining_pipeline.products.licence_scene import (
        FENCE_RADIUS_M,
        STRIP,
        assemblage_channels,
        geochemistry_layers,
        model_check_channels,
    )

    population = SimpleNamespace(
        name="Soil",
        method="laboratory (IC40A)",
        values=pd.DataFrame(
            {
                "element": "Cu",
                "easting": [WEST, WEST + 10, WEST + 20],
                "northing": [SOUTH] * 3,
                "value_ppm": [10.0, 200.0, np.nan],
                "censored": [False, False, True],
            }
        ),
        fence=lambda element: 100.0,
    )
    (layer,) = geochemistry_layers(
        population, ["Cu"], lambda e, n: np.zeros(np.shape(e)), visible=True
    )
    assert layer["group"] == "Surface samples: Cu"
    # A tetrahedron a sample, standing on the ground with its apex 4/3 of its size up; the one
    # above the fence stands taller, the censored one is grey.
    assert layer["extent_m"][2] == pytest.approx(0.0, abs=1e-3)
    assert layer["extent_m"][5] == pytest.approx(4 / 3 * FENCE_RADIUS_M)
    assert "fence (100 ppm)" in layer["legend"]["note"] and STRIP == 64

    assemblages = pd.DataFrame(
        {
            "hole_id": ["H1"] * 3,
            "from_m": [0.0, 5.0, 9.0],
            "to_m": [5.0, 9.0, 12.0],
            "assemblage": "phyllic",
            "status": ["present", "absent", "not_logged"],
        }
    )
    (channel,) = assemblage_channels(assemblages, {"phyllic": "sericite with pyrite"})["H1"]
    assert channel["label"] == "Alteration: sericite with pyrite (logged)"
    assert [row["value"] for row in channel["intervals"]] == ["present", "not logged"]
    # A 2.5-D section and a 3-D model judging the same ground keep a channel each.
    checks = pd.DataFrame(
        {
            "hole_id": ["H1", "H1"], "comparison": ["sulphides", "sulphides"],
            "quantity": ["chargeability_mv_v"] * 2, "source": ["IP 2.5-D", "IP 3-D"],
            "from_m": [10.0, 12.0], "to_m": [30.0, 28.0], "peak": [22.5, 18.0],
            "threshold": [15.0, 16.0], "inside_doi": [1.0, 1.0], "logged": ["pyrite 2", ""],
            "ensemble_agreement": [np.nan, np.nan], "verdict": ["explained", "not_explained"],
        }
    )  # fmt: skip
    section, volume = model_check_channels(checks)["H1"]
    assert section["key"] == "model_check_sulphides_IP_2_5_D"
    assert section["label"] == "Model check: sulphides (IP 2.5-D)"
    assert section["intervals"][0]["value"] == "explained by the log"
    assert volume["intervals"][0]["value"] == "not explained by the log"
    # A peak is written as the sheets write a number, never with an exponent.
    checks.loc[0, ["peak", "threshold"]] = [12345.6, 0.00004]
    (section, _) = model_check_channels(checks)["H1"]
    assert section["intervals"][0]["method"].startswith("peak 12,350 against 0.00004;")
    # The database's core pXRF channels give way to the element tracks; its other channels stay.
    assert _core_pxrf_channel("pxrf_bruker_cu") and _core_pxrf_channel("pxrf_reference_s")
    assert not _core_pxrf_channel("pxrf_rock_class") and not _core_pxrf_channel("logged_lithology")


def test_a_models_only_scope_is_contoured_at_its_own_cutoffs(tmp_path):
    import pyvista as pv

    from mining_pipeline.products.licence_scene import model_shells

    scope = tmp_path / "block_GROUND_B01"
    scope.mkdir()
    grid = pv.ImageData(
        dimensions=(21, 21, 11), spacing=(20.0, 20.0, 20.0), origin=(WEST, SOUTH, 600.0)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(-(((centres - [WEST + 200, SOUTH + 200, 760.0]) / 80.0) ** 2).sum(axis=1))
    mesh.cell_data["susceptibility_si"] = 0.001 + 0.05 * blob
    mesh.cell_data["sensitivity"] = np.ones(mesh.n_cells)
    mesh.cell_data["sensitivity_doi_index"] = np.full(mesh.n_cells, 0.1)
    mesh.save(scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu")
    (scope / "block_GROUND_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "display_cutoff": {"min_sensitivity_percentile": 25.0},
                "body_absolute_levels_si": [0.02],
                "depth_core_m": 400.0,
                "campaign_status": "PROVISIONAL_NON_SCORING",
                "inducing_field": {
                    "amplitude_nt": 59_000.0,
                    "inclination_deg": 69.0,
                    "declination_deg": -10.0,
                },
                "depth_of_investigation": {
                    "status": "ESTIMATED",
                    "basis": "reference_pair",
                    "threshold": 0.3,
                },
            }
        ),
        encoding="utf-8",
    )
    shells = model_shells(
        scope,
        tmp_path / "shells",
        lambda e, n: np.full(np.shape(e), 800.0),
        EPSG,
        levels_si=(0.01,),
    )
    assert {shell["quantity"] for shell in shells} == {"susceptibility"}
    # Only fixed levels: its run's, ranked as its run ranks them, and apart from them the view's
    # level the run does not record.
    assert {shell["level_kind"] for shell in shells} == {"absolute"}
    assert [(shell["level"], shell["rank"], shell["level_of"]) for shell in shells] == [
        (0.02, 0, "run"),
        (0.01, 0, "view"),
    ]
    assert all(Path(shell["path"]).is_relative_to(tmp_path / "shells") for shell in shells)
    # Each shell carries the qualification the run would have given it, from the scope's own
    # records, not the empty record of a model without metadata.
    assert {shell["field_nt"] for shell in shells} == {59_000.0}
    assert {shell["doi_basis"] for shell in shells} == {"reference_pair"}
    assert all("PROVISIONAL_NON_SCORING" in shell["decision_basis"] for shell in shells)


def test_the_operation_takes_its_declared_settings_and_runs():
    from mining_pipeline.engine.phase_registry import operation_spec
    from mining_pipeline.engine.workflows.interpretation_scene import SceneSpec

    operation = operation_spec("interpretation.scene")
    assert operation.native_keys == set(SceneSpec.model_fields)
    assert "database_run" in operation.run_folder_inputs
    with pytest.raises(ValueError, match="unknown scientific workflow"):
        operation_spec("drilling.log-scene")


def _area_specifications(tmp_path: Path) -> tuple[Path, Path]:
    """Two drilling specifications of one register: ``west`` whose extent holds only the west
    half of the holes, then ``whole`` holding them all."""

    import geopandas as gpd
    from shapely.geometry import box

    from tests.helpers.historical import write_drill_specification

    x0, y0 = WEST + 300.0, SOUTH + 300.0
    base = write_drill_specification(tmp_path / "drill", epsg=EPSG, origin=(x0, y0))
    spec = json.loads(base.read_text(encoding="utf-8"))
    inputs = tmp_path / "drill" / "inputs"
    paths = []
    for name, area in (
        ("west", box(x0, y0, x0 + 60.0, y0 + 100.0)),
        ("whole", box(x0 - 20.0, y0 - 20.0, x0 + 160.0, y0 + 120.0)),
    ):
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"name": [name]}, geometry=[area], crs=f"EPSG:{EPSG}"
        ).to_file(inputs / f"{name}.gpkg", driver="GPKG")
        path = base.parent / f"{name}.json"
        extent = {
            "footprints": [{"vector": f"../inputs/{name}.gpkg"}],
            "buffer_m": 0.0,
            "clip_to_boundary": False,
        }
        path.write_text(
            json.dumps({**spec, "grid": {"extent": extent, "cell_m": 10.0}}), encoding="utf-8"
        )
        paths.append(path)
    return paths[0], paths[1]


def test_historical_holes_and_trenches_stand_where_their_specification_places_them(tmp_path):
    from mining_pipeline.core.drilling.hole_support import read_specification_holes
    from mining_pipeline.core.terrain.terrain_sampling import SceneRasterTerrain
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    spec = _spec(tmp_path)
    west, whole = _area_specifications(tmp_path)
    table = tmp_path / "endpoints.csv"
    pd.DataFrame(
        {
            "Нэр": ["K-1 again", "К-9 test"],
            "Эхлэл_E": [WEST + 300.0, WEST + 600.0],
            "Эхлэл_N": [SOUTH + 300.0, SOUTH + 600.0],
            "Төгсгөл_E": [WEST + 400.0, WEST + 700.0],
            "Төгсгөл_N": [SOUTH + 300.0, SOUTH + 600.0],
        }
    ).to_csv(table, index=False, encoding="utf-8-sig")
    for trench, zones in (
        ("K-1", [(0, 10, "CRUSH")]),
        ("K-9", [(10, 30, "CRUSH"), (40, 45, "QV")]),
    ):
        folder = tmp_path / "tables" / trench / "csv"
        folder.mkdir(parents=True)
        pd.DataFrame(
            [{"HOLE_ID": trench, "FROM": a, "TO": b, "ZONE": zone} for a, b, zone in zones]
        ).to_csv(folder / f"{trench}_ZONE.csv", index=False)

    facts = execute(
        spec,
        tmp_path / "out",
        drill_specs=[west, whole],
        trenches=table,
        trench_tables=[tmp_path / "tables"],
    )

    # Each hole is drawn once, from the first specification whose extent holds it; the recent
    # hole the specifications also read is the database run's to draw, not theirs.
    history = facts["historical"]
    assert history["holes_by_specification"] == {"west.json": 2, "whole.json": 3}
    assert history["trenches"] == ["K-1", "K-9"]
    drawn = json.loads((tmp_path / "out" / "Scene_Drill_Logs.json").read_text(encoding="utf-8"))
    holes = {hole["id"]: hole for hole in drawn["holes"]}
    assert sorted(holes) == ["DH-3694-1", "DH-3694-2", "DH-3694-3", "DH-3694-4", "DH-3694-7"]
    assert {hole["kind"] for hole in holes.values()} == {"historical"}
    terrain = SceneRasterTerrain(Path(tmp_path / "dem.tif"), epsg=EPSG, fallback=np.nan)
    placed = read_specification_holes(west, epsg=EPSG, terrain=terrain).collars.set_index("hole_id")
    assert holes["DH-3694-1"]["e"] == pytest.approx(placed.loc["DH-3694-1", "easting"])
    assert "west.json" in holes["DH-3694-1"]["position_basis"]
    # The register's per cent is shown in ppm beside the database's logs; the logged class
    # carries the recorded description.
    channels = {
        channel["key"]: channel
        for log in drawn["logs"]
        if log["hole_id"] == "DH-3694-1"
        for channel in log["channels"]
    }
    copper = channels["historical_cu_ppm"]
    assert copper["unit"] == "ppm"
    assert [row["value"] for row in copper["intervals"]] == pytest.approx([70.0, 1200.0])
    classes = channels["historical_log_class"]["intervals"]
    assert [row["value"] for row in classes] == ["cover", "granodiorite"]
    assert classes[1]["notes"] == "Выветрелые гранодиориты"
    page = (tmp_path / "out" / facts["html"]).read_text(encoding="utf-8")
    assert "Historical trenches" in page and "crush zone" in page and "quartz vein" in page


def _map_hole(
    drill: Path, number: int, offset: tuple[float, float], depth: float | None = None
) -> None:
    """Add a hole to the test specifications' map-position table, which their register does
    not hold, at ``depth`` (none recorded without)."""

    table = drill / "inputs" / "map_positions.csv"
    rows = pd.read_csv(table)
    x0, y0 = WEST + 300.0, SOUTH + 300.0
    extra = {
        "hole_id": f"DH-3694-{number}",
        "easting": x0 + offset[0],
        "northing": y0 + offset[1],
        "depth": depth,
    }
    pd.concat([rows, pd.DataFrame([extra])], ignore_index=True).to_csv(table, index=False)


def _register_of_record(tmp_path: Path, placement: Path) -> Path:
    """A specification whose ``historical`` block names a register of record, as the deposit
    check's does: DH-3694-1 and -7 (logged and assayed), -8 (listed, but no map or field fix
    places it) and -6 (in the register, listed by no placement), placed by ``placement``."""

    from tests.helpers.historical import write_register

    write_register(
        tmp_path / "register_of_record.xlsx",
        [("DH-3694-1", 60.0), ("DH-3694-6", 30.0), ("DH-3694-7", 57.6), ("DH-3694-8", 40.0)],
        [
            ("DH-3694-1", 0.0, 2.0, "Песчано-дресвянистые отложения"),
            ("DH-3694-1", 2.0, 60.0, "Выветрелые гранодиориты"),
            ("DH-3694-7", 0.0, 57.6, "Брекчия дробления"),
        ],
        [{"hole_id": "DH-3694-1", "from_m": 20.0, "to_m": 22.0, "cu_pct": 0.12}],
    )
    path = tmp_path / "check.json"
    path.write_text(
        json.dumps(
            {
                "historical": {
                    "register_workbook": "register_of_record.xlsx",
                    "placements": [
                        {
                            "drill_spec": placement.relative_to(tmp_path).as_posix(),
                            "holes": ["DH-3694-1", "DH-3694-7", "DH-3694-8"],
                            "basis": "the test sheet",
                        }
                    ],
                    "analyses": {
                        "composite_length_m": 2.0,
                        "minimum_coverage": 0.5,
                        "elements": {
                            "Cu": {
                                "unit": "%",
                                "columns": [
                                    {
                                        "column": "cu_pct",
                                        "method": "historical spectral",
                                        "method_weight": 0.5,
                                    }
                                ],
                            }
                        },
                        "verification_tiers": {
                            "default": 0.85,
                            "checked_tokens": [],
                            "withheld_tokens": [],
                            "notes": [],
                        },
                    },
                    "rock_units": {
                        "units": [
                            {"name": "cover", "tokens": ["отложени"], "host": None},
                            {
                                "name": "granodiorite",
                                "tokens": ["гранодиорит"],
                                "host": "felsic_intrusive",
                                "intrusive": True,
                            },
                        ],
                        "basis": "test",
                    },
                    "basis": "the test register of record",
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def test_a_register_of_record_draws_its_holes_and_says_which_it_cannot_place(tmp_path):
    """The register of record's holes stand where their placement puts them, ahead of the drill
    specifications' own reading of them; the drill specifications draw the holes it does not
    hold. A hole it holds but nothing places is noted and not drawn, a located hole of no
    recorded depth is drawn as its collar only, and a hole on the maps that no placement lists
    and no drill specification's extent holds is noted as not drawn."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    spec = _spec(tmp_path)
    west, whole = _area_specifications(tmp_path)
    _map_hole(tmp_path / "drill", 5, (70.0, 20.0))
    _map_hole(tmp_path / "drill", 10, (400.0, 400.0), depth=50.0)
    check = _register_of_record(tmp_path, whole)

    facts = execute(spec, tmp_path / "out", historical_spec=check, drill_specs=[west, whole])

    history = facts["historical"]
    assert history["register_of_record"] == {
        "specification": "check.json",
        "register_workbook": "register_of_record.xlsx",
        "holes": 2,
        "collars_without_depth": [],
        "not_placed": {
            "DH-3694-8": "whole.json gives it no map position or field fix",
            "DH-3694-6": "no placement lists it (in register_of_record.xlsx)",
        },
        "unlisted_on_maps": {
            "DH-3694-10": "whole.json locates it on its maps, but no placement lists it and no "
            "drilling specification's extent holds it"
        },
    }
    # West reads DH-3694-1 and -7 first, but the register of record places them; the drill
    # specifications draw the map's own holes.
    assert history["holes_by_specification"] == {"whole.json": 4, "west.json": 1}
    assert history["collars_without_depth"] == {"DH-3694-5": "whole.json"}
    assert not any("DH-3694-5" in note for note in history["notes"])
    assert (
        facts["layers"]["historical_holes"],
        facts["layers"]["historical_collars_without_depth"],
    ) == (5, 1)
    drawn = json.loads((tmp_path / "out" / "Scene_Drill_Logs.json").read_text(encoding="utf-8"))
    holes = {hole["id"]: hole for hole in drawn["holes"]}
    assert sorted(holes) == [f"DH-3694-{n}" for n in (1, 2, 3, 4, 5, 7)]
    assert "whole.json" in holes["DH-3694-1"]["position_basis"]
    channels = {
        channel["key"]: channel
        for log in drawn["logs"]
        if log["hole_id"] == "DH-3694-1"
        for channel in log["channels"]
    }
    units = channels["historical_rock_unit"]["intervals"]
    assert [row["value"] for row in units] == ["cover", "granodiorite"]
    assert units[1]["notes"] == "Выветрелые гранодиориты"
    assert [row["value"] for row in channels["historical_cu_ppm"]["intervals"]] == [1200.0]
    # A description no rock unit holds is not classed, its text kept.
    crush = next(log for log in drawn["logs"] if log["hole_id"] == "DH-3694-7")["channels"][0]
    assert [row["value"] for row in crush["intervals"]] == ["not classed"]
    # The collar-only hole has a collar and nothing below it.
    collar = holes["DH-3694-5"]
    assert collar["collar_only"] is True and collar["depth_m"] is None and not collar["surveys"]
    assert "Depth never recorded" in collar["survey_record"]
    scene = read_scene_payload(tmp_path / "out" / facts["html"])
    assert {hole["id"] for hole in scene["drillholes"] if hole.get("collar_only")} == {"DH-3694-5"}
    notes = scene["scene_notes"]
    assert any(note.startswith("The historical holes of the register of record") for note in notes)
    assert any("drawn as its collar only" in note for note in notes)
    assert any(note.startswith("Historical hole DH-3694-8 is in the register") for note in notes)
    assert any(note.startswith("Historical hole DH-3694-10 is on the historical") for note in notes)


def test_a_collar_only_hole_is_a_post_on_its_collar_named_and_picked_as_any_hole():
    """A hole whose depth was never recorded has no path below the ground: the page draws a post
    of a few trace radii on its collar, which the hole's other symbols are sized without."""

    from mining_pipeline.engine.workflows.drill_logs import MeasuredHole
    from mining_pipeline.products.drill_style import drillhole_path, drillhole_style

    collar = {
        "id": "DH-5",
        "kind": "historical",
        "collar_only": True,
        "e": 100.0,
        "n": 200.0,
        "z": 900.0,
        "position_basis": "map",
        "elevation_basis": "terrain",
        "survey_record": "never recorded",
    }
    traced = {
        **{key: collar[key] for key in ("kind", "e", "n", "z")},
        "id": "DH-1",
        "depth_m": 110.0,
        "azimuth_reference": "grid",
        "surveys": [{"depth_m": 0.0, "azimuth_deg": 0.0, "dip_deg_below_horizontal": 90.0}],
    }
    style = drillhole_style({"drillholes": [collar, traced]})
    assert style["reference_length_m"] == pytest.approx(110.0)
    assert drillhole_path(collar) is None
    post = drillhole_path(collar, post_m=style["collar_post_m"])
    assert post is not None
    assert np.asarray(post["points"]) == pytest.approx(
        np.array([[100.0, 200.0, 900.0], [100.0, 200.0, 905.0]])
    )
    assert "never recorded" in post["path_basis"]
    MeasuredHole.model_validate(collar)
    with pytest.raises(ValueError, match="collar-only"):
        MeasuredHole.model_validate({**collar, "depth_m": 10.0})
    with pytest.raises(ValueError, match="needs its depth"):
        MeasuredHole.model_validate({**collar, "collar_only": None})


def test_the_facts_count_the_drilled_holes_apart_from_the_proposed_ones(tmp_path):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from tests.helpers.proposed import drill_run
    from tests.test_drill_pxrf_tracks import database_run

    spec = _spec(tmp_path)
    west, whole = _area_specifications(tmp_path)
    database = database_run(
        tmp_path / "database",
        holes={"DH1": (WEST + 400.0, SOUTH + 600.0), "DH2": (WEST + 500.0, SOUTH + 600.0)},
        epsg=EPSG,
    )
    designed = drill_run(tmp_path / "designed", WEST + 500.0, SOUTH + 500.0, epsg=EPSG)
    facts = execute(
        spec,
        tmp_path / "out",
        database_run=database,
        drill_specs=[west, whole],
        drill_runs=[designed],
    )
    # Two database holes and five historical ones are drilled; the four proposed ones are
    # counted beside them, not among them.
    layers = facts["layers"]
    assert (layers["holes"], layers["historical_holes"], layers["proposed_holes"]) == (7, 5, 4)
    assert len(read_scene_payload(tmp_path / "out" / facts["html"])["drillholes"]) == 11
    # A view of proposed holes alone draws no drilled hole.
    alone = execute(spec, tmp_path / "alone", drill_runs=[designed])["layers"]
    assert (alone["holes"], alone["proposed_holes"]) == (0, 4)


#: Run in the page once it has loaded: where the programme's ground images are listed, which
#: ground image the page opens on, the legend of the collar slope once it is chosen, and what
#: the pointer reads of it at the middle of its extent.
COLLAR_GROUND_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const out=document.createElement('pre');out.id='collar-ground';
 const done=result=>{out.textContent=JSON.stringify(result);document.body.append(out);};
 try{
  const select=document.getElementById('drape-drilling');
  const opening=S.surfaces[surfaceIndex].name;
  const slope=[...select.options].find(o=>o.textContent==='Collar slope');
  select.value=slope.value;select.dispatchEvent(new Event('change'));
  const result={opening,
   group:select.closest('details.layer-group').id,
   lists:[...select.querySelectorAll('optgroup')].map(g=>[g.label,[...g.querySelectorAll('option')].map(o=>o.textContent)]),
   legend:document.getElementById('legend').textContent,
   terrain:[...document.querySelectorAll('#surface-legend>div')].map(row=>row.textContent)};
  const [w,s,e,n]=S.surfaces[surfaceIndex].extent,reader=SceneProbe.drapeReader(S.surfaces,()=>{});
  const probe=()=>{const reading=reader.read(surfaceIndex,(w+e)/2,(s+n)/2);if(reading.kind==='loading'){setTimeout(probe,20);return;}
   result.probe=reading;done(result);};
  probe();
 }catch(error){done({error:String(error.stack||error)});}
},50));
"""


HOLE_COLOUR_CHECKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const out=document.createElement('pre');out.id='holes';
 try{
  showGround=showFloor=false;draw();
  const kinds={};holes.forEach(o=>{if(o.kind!=='proposed')kinds[o.kind]=(kinds[o.kind]||0)+1;});
  const colours={};three.holeSymbols().forEach(s=>{colours[holes[s.hole].kind]=s.pieces[0].colour;});
  out.textContent=JSON.stringify({kinds,colours,
   legend:document.getElementById('legend-layers').textContent});
 }catch(error){out.textContent=JSON.stringify({error:String(error.stack||error)});}
 document.body.append(out);
},50));
"""


def test_current_and_historical_holes_are_drawn_and_keyed_each_in_its_campaigns_colour(tmp_path):
    """The database's holes are the current drilling's, drawn neon magenta; the historical
    holes a drilling specification places are drawn in the historical holes' sage; the legend
    names both."""

    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from mining_pipeline.products import color_ramps
    from tests.test_drill_pxrf_tracks import database_run

    spec = _spec(tmp_path)
    west, whole = _area_specifications(tmp_path)
    database = database_run(
        tmp_path / "database", holes={"DH1": (WEST + 400.0, SOUTH + 600.0)}, epsg=EPSG
    )
    facts = execute(spec, tmp_path / "out", database_run=database, drill_specs=[west, whole])
    browser = require_browser("drilled holes in their campaigns' colours")
    page = (tmp_path / "out" / facts["html"]).read_text(encoding="utf-8")
    result = browser_result(
        browser, tmp_path, before_first_draw(page, HOLE_COLOUR_CHECKS), "holes",
        window="1200,900", budget_ms=4000, timeout=90,
    )  # fmt: skip
    assert "error" not in result, result
    assert result["kinds"] == {"current": 1, "historical": 5}
    current, historical = result["colours"]["current"], result["colours"]["historical"]
    assert current == pytest.approx(color_ramps.hex_to_rgb(color_ramps.DRILL_TRACE_COLOUR))
    assert historical == pytest.approx(color_ramps.hex_to_rgb(color_ramps.HISTORICAL_HOLE_COLOUR))
    assert "Current drill hole" in result["legend"] and "Historical drill hole" in result["legend"]


def _cell_centres(mask: dict) -> np.ndarray:
    from mining_pipeline.products.scene_compose import mask_cells

    held, _, origin, cell = mask_cells(mask)
    k, j, i = np.nonzero(held)
    return origin + (np.column_stack((i, j, k)) + 0.5) * cell


def test_a_shell_is_drawn_as_its_model_cells_inside_and_beyond_its_doi(tmp_path):
    """A shell is drawn as its model's cells that reach its level (the owner's decision of
    9 December 2026), nothing cut at the depth of investigation: its cells reach below the
    resolved ground, those beyond it marked to be drawn faint; ground outside the footprint its
    run drew within is left out."""

    import pyvista as pv
    from shapely.geometry import box

    from mining_pipeline.products.licence_scene import model_shells, name_scopes
    from mining_pipeline.products.scene_solids import shell_cells

    scope = tmp_path / "block_GROUND_B01"
    scope.mkdir()
    grid = pv.ImageData(
        dimensions=(21, 21, 11), spacing=(20.0, 20.0, 20.0), origin=(WEST, SOUTH, 600.0)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(-(((centres - [WEST + 200, SOUTH + 200, 720.0]) / 80.0) ** 2).sum(axis=1))
    mesh.cell_data["susceptibility_si"] = 0.001 + 0.05 * blob
    # The data resolve the ground above 720 m only.
    mesh.cell_data["sensitivity_doi_index"] = np.where(centres[:, 2] > 720.0, 0.1, 0.6)
    model = scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu"
    mesh.save(model)
    (scope / "block_GROUND_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps({"depth_of_investigation": {"status": "ESTIMATED", "threshold": 0.2}}),
        encoding="utf-8",
    )
    shells = model_shells(
        scope,
        tmp_path / "shells",
        lambda e, n: np.full(np.shape(e), 800.0),
        EPSG,
        levels_si=(0.01, 0.02),
    )
    # A shell the view contoured itself names the model it came from.
    assert {shell["authoritative_vtu"]["path"] for shell in shells} == {str(model)}
    ground = lambda e, n: np.full(np.shape(e), 800.0)  # noqa: E731
    record_doi_levels(shells, magnetic=0.2, ip=0.4)
    shell_cells(shells, ground)
    for shell in shells:
        drawn = _cell_centres(shell["cell_mask"])
        assert drawn[:, 2].min() < 720.0 < drawn[:, 2].max()
        assert "beyond" in shell["cell_mask"]
        assert 0.0 < shell["inside_doi_fraction"] < 1.0
        assert shell["inside_doi_basis"] == "sensitivity_doi_index at most 0.2"
        assert not {"doi_solid", "beyond_doi", "display_shell"} & set(shell)
    # Ground outside the footprint the run drew within is left out of the cells and the share
    # alike: the cells stop at its edge (here through the blob's centre), and the share of the
    # symmetric blob inside the DOI stays what it was.
    edge = WEST + 200.0
    halves = [
        {key: value for key, value in shell.items() if key != "cell_mask"}
        | {"footprint_wkt": box(WEST, SOUTH, edge, SOUTH + 400).wkt}
        for shell in shells
    ]
    record_doi_levels(halves, magnetic=0.2, ip=0.4)
    shell_cells(halves, ground)
    for whole, half in zip(shells, halves, strict=True):
        assert _cell_centres(half["cell_mask"])[:, 0].max() < edge
        assert half["inside_doi_fraction"] == pytest.approx(whole["inside_doi_fraction"], abs=0.1)
    name_scopes(
        shells,
        [("Far", box(WEST + 5_000, SOUTH, WEST + 6_000, SOUTH + 1_000)),
         ("Near", box(WEST, SOUTH, WEST + 400, SOUTH + 400))],
    )  # fmt: skip
    assert {(shell["scope_area"], shell["scope_method"]) for shell in shells} == {
        ("Near", "ground magnetics")
    }


def test_a_joint_models_conductor_is_judged_by_the_resistivitys_doi(tmp_path):
    """A conductor shell holds the model's cells whose conductivity in mS/m reaches its level and
    is judged against the resistivity's DOI index, not the chargeability's; its inversion is
    headed as conductors and is drawn on the resistivity palette, darker at its core."""

    import pyvista as pv
    from shapely.geometry import box

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.licence_scene import name_scopes
    from mining_pipeline.products.scene_compose import shell_colour
    from mining_pipeline.products.scene_solids import shell_cells

    grid = pv.ImageData(
        dimensions=(21, 21, 11), spacing=(20.0, 20.0, 20.0), origin=(WEST, SOUTH, 600.0)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(-(((centres - [WEST + 200, SOUTH + 200, 720.0]) / 80.0) ** 2).sum(axis=1))
    mesh.cell_data["conductivity_ms_m"] = 1.0 + 40.0 * blob
    # The resistivity is resolved above 720 m; the chargeability nowhere, so a conductor judged
    # against the chargeability's DOI would lie wholly beyond it.
    mesh.cell_data["doi_dc_index"] = np.where(centres[:, 2] > 720.0, 0.1, 0.6)
    mesh.cell_data["doi_ip_index"] = np.full(len(centres), 0.9)
    model = tmp_path / "IP_3D_Chargeability_Model_v01.vtu"
    mesh.save(model)
    shells: list[dict] = [
        {
            "scope": "run-1: IP_3D_Conductors",
            "quantity": "conductivity",
            "quantity_field": "conductivity_ms_m",
            "authoritative_vtu": {"path": str(model)},
            "level": level,
            "percentile": percentile,
            "level_kind": "percentile",
            "display_cell_m": 20.0,
            "core_depth_m": 300.0,
            "centroid_easting_m": WEST + 200.0,
            "centroid_northing_m": SOUTH + 200.0,
        }
        for percentile, level in ((90.0, 12.0), (97.0, 25.0))
    ]
    ground = lambda e, n: np.full(np.shape(e), 800.0)  # noqa: E731
    record_doi_levels(shells, magnetic=0.2, ip=0.4)
    shell_cells(shells, ground)
    for shell in shells:
        assert shell["inside_doi_basis"] == "doi_dc_index at most 0.4"
        assert 0.0 < shell["inside_doi_fraction"] < 1.0
        drawn = _cell_centres(shell["cell_mask"])
        assert drawn[:, 2].max() > 720.0
    name_scopes(shells, [("Near", box(WEST, SOUTH, WEST + 400, SOUTH + 400))])
    assert {shell["scope_method"] for shell in shells} == {"3-D IP conductors"}
    # A conductor is coloured as the resistivity it is (1000 over 12 and 25 mS/m: 83 and 40
    # ohm m) on the resistivity scale, so the more conductive core is the darker.
    halo, core = (shell_colour("conductivity", shell["level"], "mS/m") for shell in shells)
    viridis = color_ramps.palette_of("conductivity_ms_m")
    assert viridis == color_ramps.palette_of("resistivity") == "resistivity"
    for colour, ohm_m in ((halo, 1000 / 12), (core, 1000 / 25)):
        assert colour == shell_colour("resistivity", ohm_m, "ohm m")
        assert colour == color_ramps.solid_colour(
            color_ramps.sample(viridis, color_ramps.shell_scale_position("resistivity", ohm_m))
        )
    assert color_ramps.oklch(core)[0] < color_ramps.oklch(halo)[0]
    assert halo != shell_colour("chargeability", 12.0, "mV/V")


def test_a_joint_models_resistors_are_headed_and_coloured(tmp_path):
    """A resistor shell holds the model's cells whose resistivity in ohm m reaches its level and
    is judged against the resistivity's DOI index, not the chargeability's. Its inversion is
    headed as resistors. It is drawn by its level on the resistivity scale, lighter at its core,
    as the conductors are drawn darker on the same scale, and the view's notes say so, and that
    every shell opens hidden, not an anomaly body (the owner's decision of 14 December 2026)."""

    import pyvista as pv
    from shapely.geometry import box

    from mining_pipeline.engine.workflows.interpretation_scene import _notes
    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.licence_scene import name_scopes
    from mining_pipeline.products.scene_compose import shell_colour
    from mining_pipeline.products.scene_solids import shell_cells

    grid = pv.ImageData(
        dimensions=(21, 21, 11), spacing=(20.0, 20.0, 20.0), origin=(WEST, SOUTH, 600.0)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(-(((centres - [WEST + 200, SOUTH + 200, 720.0]) / 80.0) ** 2).sum(axis=1))
    mesh.cell_data["resistivity_ohm_m"] = 100.0 + 4000.0 * blob
    # The resistivity is resolved above 720 m; the chargeability nowhere.
    mesh.cell_data["doi_dc_index"] = np.where(centres[:, 2] > 720.0, 0.1, 0.6)
    mesh.cell_data["doi_ip_index"] = np.full(len(centres), 0.9)
    model = tmp_path / "IP_3D_Chargeability_Model_v01.vtu"
    mesh.save(model)
    common = {
        "authoritative_vtu": {"path": str(model)},
        "display_cell_m": 20.0,
        "core_depth_m": 300.0,
        "centroid_easting_m": WEST + 200.0,
        "centroid_northing_m": SOUTH + 200.0,
    }
    # No quantity_field: the view finds the resistivity under the quantity's own field name.
    resistors: list[dict] = [
        {
            **common,
            "scope": "run-1: IP_3D_Resistors",
            "quantity": "resistivity",
            "level": level,
            "percentile": percentile,
            "level_kind": "percentile",
        }
        for percentile, level in ((90.0, 1200.0), (97.0, 2500.0))
    ]
    beside: list[dict] = [
        {
            **common,
            "scope": "run-1: IP_3D_Conductors",
            "quantity": "conductivity",
            "level": 12.0,
            "percentile": 90.0,
            "level_kind": "percentile",
        },
        {
            **common,
            "scope": "run-1: IP_3D",
            "quantity": "chargeability",
            "level": 20.0,
            "percentile": None,
            "level_kind": "absolute",
        },
    ]
    record_doi_levels(resistors, magnetic=0.2, ip=0.4)
    shell_cells(resistors, lambda e, n: np.full(np.shape(e), 800.0))
    for shell in resistors:
        assert shell["inside_doi_basis"] == "doi_dc_index at most 0.4"
        assert len(_cell_centres(shell["cell_mask"]))
    shells = [*resistors, *beside]
    name_scopes(shells, [("Near", box(WEST, SOUTH, WEST + 400, SOUTH + 400))])
    assert {shell["scope_method"] for shell in resistors} == {"3-D IP resistors"}

    halo, core = (shell_colour("resistivity", shell["level"], "ohm m") for shell in resistors)
    viridis = color_ramps.palette_of("resistivity_ohm_m")
    assert viridis == color_ramps.palette_of("resistivity")
    assert halo == color_ramps.solid_colour(
        color_ramps.sample(viridis, color_ramps.shell_scale_position("resistivity", 1200.0))
    )
    # Up viridis toward its yellow end: the more resistive core is the lighter and the yellower,
    # and neither takes the conductor's or the chargeability shell's colour beside it.
    assert color_ramps.oklch(core)[0] > color_ramps.oklch(halo)[0] and core[0] > halo[0]
    others = {shell_colour(shell["quantity"], shell["level"], None) for shell in beside}
    assert not {halo, core} & others

    notes = " ".join(_notes(Path("ground.tif"), historical=False))
    assert "its resistors, the resistivity in ohm m" in notes
    assert "Conductors and resistors are context, not deposit candidates." in notes
    assert "The page opens on the shells that are bodies" not in notes
    assert (
        "Every shell, its certain core and widest extent and each section's resistivity are "
        "hidden when the page opens" in notes
    )
    assert "not an anomaly body, and carries no deposit hypothesis" in notes


def test_every_shell_opens_hidden_and_lists_only_its_models_declared_levels():
    """The view opens with every model shell hidden, one tick away under Geophysics (the owner's
    decision of 14 December 2026, where from 10 December the shells at and above each model's
    body level opened shown): whatever its quantity, level, campaign or fit, and its certain core
    and widest extent too. A shell is the model drawn at one of its levels, not an anomaly body;
    the anomaly bodies, under Deposit hypotheses, open shown by their own rule. A magnetic model
    lists only its declared levels (susceptibility at 0.01 and 0.05 SI, magnetisation amplitude
    at 0.01 SI), and a model with no shell at a declared level says so."""

    from mining_pipeline.core.datasets.scientific_scene import ScientificScene
    from mining_pipeline.engine.workflows.interpretation_scene import SceneSpec
    from mining_pipeline.products.licence_scene import magnetic_levels, open_shells

    levels = SceneSpec.model_fields["magnetic_shells"].default

    def shell(scope, quantity, level_kind, percentile=None, rank=0, level=None, **extra):
        return {
            "name": f"{scope} {quantity} {level_kind} {percentile} {rank} {level}",
            "scope": scope,
            "quantity": quantity,
            "level_kind": level_kind,
            "percentile": percentile,
            "rank": rank,
            "level": level,
            "scope_area": "North",
            **extra,
        }

    diagnostic = {"planning_excluded": True, "exclusion_reason": "diagnostic only"}
    mag = "mag-r1: block_GROUND_A"
    magnetic = [
        shell(mag, "mvi_amplitude", "percentile", 90.0, level=0.004, **diagnostic),
        shell(mag, "mvi_amplitude", "absolute", rank=0, level=0.01, **diagnostic),
        shell(mag, "mvi_amplitude", "absolute", rank=1, level=0.02, **diagnostic),
        shell(mag, "susceptibility", "percentile", 97.0, level=0.03, **diagnostic),
        shell(mag, "susceptibility", "percentile", 90.0, level=0.008, **diagnostic),
        shell(mag, "susceptibility", "absolute", rank=0, level=0.01, **diagnostic),
        shell(mag, "susceptibility", "absolute", rank=1, level=0.02, **diagnostic),
        shell(mag, "susceptibility", "absolute", rank=2, level=0.05, **diagnostic),
    ]
    ip = [
        shell("ip-r1: IP_3D", "chargeability", "percentile", 90.0, level=12.0),
        shell("ip-r1: IP_3D", "chargeability", "percentile", 97.0, level=18.0),
        shell("ip-r1: IP_3D", "chargeability", "absolute", level=15.0),
        *(shell("ip-r1: IP_3D_Conductors", "conductivity", "percentile", p) for p in (90, 97)),
        *(shell("ip-r1: IP_3D_Resistors", "resistivity", "percentile", p) for p in (90, 97)),
        shell("ip-r1: IP_3D_Classes", "chargeable_conductive", "absolute", level=1.0),
        shell("ip-r1: IP_3D_Classes", "chargeable_resistive", "absolute", level=1.0),
    ]
    # A smooth model in weakly magnetic ground: no shell reaches 0.01 SI.
    weak = "mag-r2: block_GROUND_B"
    smooth = [shell(weak, "susceptibility", "absolute", rank=0, level=0.05)]
    modelled = {
        mag: {"quantities": {"susceptibility", "mvi_amplitude"}, "run_id": "mag-r1"},
        weak: {"quantities": {"susceptibility"}, "run_id": "mag-r2", "scope_area": "South"},
    }
    shells, absent = magnetic_levels([*magnetic, *ip, *smooth], levels, modelled)
    # A shell's certain core and widest extent, which the view lists beside it.
    certain = [
        {**shells[0], "certainty": kind, "certainty_of": "body:mag-r1: block_GROUND_A:s"}
        for kind in ("core", "widest")
    ]
    # Whatever a shell held before, the rule alone decides.
    for item in [*shells, *certain]:
        item["visible_default"] = True
    open_shells([*shells, *certain])

    def described(selected):
        return [(s["scope"], s["quantity"], s["level_kind"], s["percentile"], s["level"]) for s in selected]  # fmt: skip

    # Of the magnetic shells only the declared levels are listed; nothing else is dropped.
    assert described(s for s in shells if s["scope"].startswith("mag")) == [
        (mag, "mvi_amplitude", "absolute", None, 0.01),
        (mag, "susceptibility", "absolute", None, 0.01),
        (mag, "susceptibility", "absolute", None, 0.05),
        (weak, "susceptibility", "absolute", None, 0.05),
    ]
    assert len(shells) == 4 + len(ip)
    assert len(levels) == 3
    # Every shell opens hidden, and so do its certain core and widest extent; none is marked as
    # the one its quantity leads with.
    assert [s["visible_default"] for s in [*shells, *certain]] == [False] * (len(shells) + 2)
    assert not any("leading" in s for s in shells)
    # The weak model shows nothing at 0.01 SI and its list says so, under its area.
    assert absent == [
        {
            "scope": weak,
            "run_id": "mag-r2",
            "scope_area": "North",
            "quantity": "susceptibility",
            "level": 0.01,
            "unit": "SI",
        }
    ]
    # The diagnostic magnetic model keeps its qualification, hidden as every other shell.
    kept = [s for s in shells if s["scope"] == mag]
    scene = ScientificScene.from_portable(
        {"epsg": EPSG, "origin": [WEST, SOUTH, 0.0], "bodies": kept}
    ).payload
    assert all(body["planning_excluded"] for body in scene["bodies"])
    assert not any(body["visible_default"] for body in scene["bodies"])


def _magnetics_run(folder: Path, scopes: list[str], coverage: dict[str, Any]) -> Path:
    """A magnetics run that inverted ``scopes``, each holding a susceptibility model, its
    campaign data covering the survey blocks ``coverage`` gives (block id to outline)."""

    import geopandas as gpd

    for scope in scopes:
        (folder / "inversion" / scope).mkdir(parents=True)
        (folder / "inversion" / scope / f"{scope}_Scalar_Susceptibility_Model_v01.vtu").touch()
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": list(coverage)}, geometry=list(coverage.values()), crs=EPSG
    ).to_file(folder / "XV1_Phase11_Magnetic_Campaign_Data_v01.gpkg", layer="survey_coverage")
    return folder


def test_an_area_runs_one_scope_is_headed_by_the_area_its_survey_covers(tmp_path):
    """An area's magnetic run names its one inversion scope after the area (block_GROUND_Sant),
    its campaign data the survey block it read (GROUND-B01), so no block matches; the scope takes
    the run's whole survey coverage and is headed by the area it lies in, which a model with no
    shell at any declared level, and so no shell to place it, needs. A scope named after its
    block takes that block's coverage alone, and a run of several scopes falls back to none."""

    from shapely.geometry import box

    from mining_pipeline.products.licence_scene import magnetic_models

    sant, zuun = box(WEST, SOUTH, WEST + 1000, SOUTH + 1000), box(WEST + 3000, SOUTH, WEST + 4000, SOUTH + 1000)  # fmt: skip
    areas = [("Sant", sant), ("Zuun", zuun)]
    inside = {"GROUND-B01": box(WEST + 100, SOUTH + 100, WEST + 900, SOUTH + 900)}
    one = _magnetics_run(tmp_path / "sant", ["block_GROUND_Sant"], inside)
    assert magnetic_models(one, "mag-sant", areas) == {
        "mag-sant: block_GROUND_Sant": {
            "quantities": {"susceptibility"},
            "run_id": "mag-sant",
            "scope_method": "ground magnetics",
            "scope_area": "Sant",
        }
    }
    # The block the scope is named after comes first, wherever the others lie.
    blocks = {"MAG-B01": box(WEST + 3100, SOUTH + 100, WEST + 3900, SOUTH + 900), **inside}
    named = _magnetics_run(tmp_path / "named", ["block_MAG_B01"], blocks)
    assert (
        magnetic_models(named, "mag-b01", areas)["mag-b01: block_MAG_B01"]["scope_area"] == "Zuun"
    )
    # A licence-wide run's coverage is no one scope's, so a scope no block matches has no area.
    several = _magnetics_run(tmp_path / "wide", ["block_North", "block_South"], blocks)
    assert [
        model.get("scope_area") for model in magnetic_models(several, "mag-wide", areas).values()
    ] == [None, None]


def test_an_area_runs_shells_keep_to_the_ground_its_run_judged_its_model_over(tmp_path):
    """An area's run fits every reading within the area's margin but judges its model over the
    area alone, where the survey covers it, and marks those cells in_core; the shells the view
    contours again from its models keep to that ground and say so, so a block running east out
    of the area is cut at the area's edge rather than drawn across the run's whole survey. A run
    that records the ground its products are drawn within is held to that."""

    import geopandas as gpd
    import pyvista as pv
    from shapely import contains_xy, wkt
    from shapely.geometry import box

    from mining_pipeline.products import licence_scene
    from tests.helpers.coincidence import CELL, SHAPE, magnetic_run

    top = 600.0 + SHAPE[2] * CELL
    run = magnetic_run(tmp_path / "area", (WEST, SOUTH, 600.0), ((2, 13), (6, 9), (6, 9)))
    scope = run / "inversion" / "block_GROUND_B01"
    path = scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu"
    model = pv.read(path)
    centres = np.asarray(model.cell_centers().points, float)
    area = box(WEST, SOUTH, WEST + 8 * CELL, SOUTH + SHAPE[1] * CELL)
    model.cell_data["in_core"] = contains_xy(area, centres[:, 0], centres[:, 1]).astype(float)
    model.save(path)
    record_path = scope / "block_GROUND_B01_Inversion_Metadata_v01.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["inversion_area"] = {"name": "West", "margin_m": 500.0}
    record_path.write_text(json.dumps(record), encoding="utf-8")
    survey = box(WEST, SOUTH, WEST + SHAPE[0] * CELL, SOUTH + SHAPE[1] * CELL)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["GROUND-B02"]}, geometry=[survey], crs=EPSG
    ).to_file(run / "XV1_Phase11_Magnetic_Campaign_Data_v01.gpkg", layer="survey_coverage")

    def ground(eastings, northings):
        return np.full(np.shape(eastings), top)

    shells = licence_scene.model_shells(scope, tmp_path / "shells", ground, EPSG, levels_si=(0.01,))
    (shell,) = [item for item in shells if item["level"] == pytest.approx(0.01)]
    assert wkt.loads(shell["footprint_wkt"]).symmetric_difference(area).area < 1.0
    manifest = json.loads(
        (
            tmp_path / "shells" / "block_GROUND_B01" / "block_GROUND_B01_Inversion_Bodies_v01.json"
        ).read_text(encoding="utf-8")
    )
    assert manifest["footprint_basis"] == licence_scene.CORE_FOOTPRINT
    # The shell closes at the face of the last cell inside the area, on the area's edge: the
    # level is crossed between that face and the next, blanked, cell's centre, here within a
    # metre of the face.
    eastmost = float(np.asarray(pv.read(shell["path"]).points)[:, 0].max())
    assert WEST + 8 * CELL <= eastmost <= WEST + 8 * CELL + 1.0

    recorded = box(WEST, SOUTH, WEST + 5 * CELL, SOUTH + SHAPE[1] * CELL)
    record |= {"footprint_wkt": recorded.wkt, "footprint_basis": "the declared inversion area"}
    record_path.write_text(json.dumps(record), encoding="utf-8")
    shells = licence_scene.model_shells(scope, tmp_path / "again", ground, EPSG, levels_si=(0.01,))
    (shell,) = [item for item in shells if item["level"] == pytest.approx(0.01)]
    assert wkt.loads(shell["footprint_wkt"]).equals(recorded)


NOTES_ONLY_CHECKS = r"""
(() => {
 const result={};
 try{
  result.groups=[...document.querySelectorAll('#layers-magnetics details.area-group')].map(d=>({title:d.querySelector(':scope>summary').textContent.trim(),
   tick:!!d.querySelector(':scope>summary>input'),layers:d.querySelectorAll(LAYER_TICKS).length,
   levels:[...d.querySelectorAll('details.level-group')].map(level=>[level.querySelector(':scope>summary').textContent,!!level.querySelector(':scope>summary>input'),[...level.querySelectorAll('.grpnote')].map(n=>n.textContent)])}));
  // No tick in the tree switches nothing.
  result.dead=[...document.querySelectorAll('#hud details.layer-group')].filter(d=>d.querySelector(':scope>summary>input')&&!d.querySelector(LAYER_TICKS)).map(d=>d.id);
  // The area's tick still switches its shell.
  const north=document.querySelector('#layers-magnetics details.area-group>summary>input');
  north.click();result.hidden=!visible[1];north.click();result.shownAgain=visible[1];
 }catch(error){result.error=String(error&&error.stack||error);}
 const out=document.createElement('pre');out.id='notes-result';out.textContent=JSON.stringify(result);document.body.append(out);
})();
"""


def test_an_area_group_of_notes_alone_has_no_tick_that_switches_nothing(tmp_path):
    """A magnetic model with no shell at any declared level is listed by its notes alone, each
    under its level, naming the model; a group holding only such notes has no tick, while a group
    with a shell keeps one that works."""

    from mining_pipeline.products.scene_browser import render_scene_html
    from tests.helpers.scenes import _scene

    browser = require_browser("an area group without layers")
    scene = _scene()
    scene["focus_areas"] = [{"name": "North", "bounds": [-100, 0, 100, 100], "elevation_m": 0}]
    magnetic = {**scene["bodies"][0], "name": "block_A susceptibility 0.05 SI", "quantity": "susceptibility", "level_kind": "absolute", "level": 0.05, "unit": "SI", "scope": "mag-r1: block_A", "scope_area": "North", "scope_method": "ground magnetics"}  # fmt: skip
    scene["bodies"].append(magnetic)
    note = {"quantity": "susceptibility", "level": 0.01, "unit": "SI"}
    scene["absent_shells"] = [
        {
            "scope": "mag-r1: block_A",
            "run_id": "mag-r1",
            "scope_area": "North",
            "scope_method": "ground magnetics",
            **note,
        },  # fmt: skip
        {"scope": "mag-r2: block_B", "run_id": "mag-r2", "scope_method": "magnetics", **note},
    ]
    page = before_first_draw(render_scene_html(scene), NOTES_ONLY_CHECKS)
    result = browser_result(browser, tmp_path, page, "notes-result", budget_ms=4000)
    assert "error" not in result, result["error"]
    absent = "Magnetic susceptibility ≥ 0.01 SI (fixed cutoff)"
    assert result["groups"] == [
        {"title": "North", "tick": True, "layers": 1, "levels": [
            ["Magnetic susceptibility ≥ 0.05 SI (fixed cutoff)", True, []],
            [absent, False, ["ground magnetics: no shell at this level"]],
        ]},
        {"title": "Licence-wide", "tick": False, "layers": 0, "levels": [
            [absent, False, ["magnetics: no shell at this level"]],
        ]},
    ]  # fmt: skip
    assert result["dead"] == []
    assert (result["hidden"], result["shownAgain"]) == (True, True)


@pytest.mark.parametrize(
    ("quantity", "field", "scope_name", "unit", "factor"),
    [
        ("conductivity", "conductivity_ms_m", "IP_3D_Conductors", "mS/m", 1.0),
        # Ten times the conductor case in ohm m: the held cluster sits at the 100,000 ohm m
        # ceiling, the lone unheld cell at 30,000 ohm m.
        ("resistivity", "resistivity_ohm_m", "IP_3D_Resistors", "ohm m", 10.0),
    ],
)
def test_a_resistivity_shell_leaves_out_the_cells_its_run_recorded_held_at_a_bound(
    tmp_path, quantity, field, scope_name, unit, factor
):
    """A conductor or resistor shell records the scale its run contoured on and the model field
    marking the cells the inversion held at a bound it was given. The view reads the model's
    cells by that record, so the shell leaves the held cells out. A shell recorded before the
    record existed holds them, as it was drawn then."""

    import pyvista as pv

    from mining_pipeline.core.magnetics import bodies
    from mining_pipeline.products.scene_solids import shell_cells

    scope = tmp_path / "IP_3D"
    scope.mkdir()
    grid = pv.ImageData(
        dimensions=(31, 31, 16), spacing=(20.0, 20.0, 20.0), origin=(WEST, SOUTH, 500.0)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    # For a conductor, 1 mS/m around a broad 20 mS/m conductor; in one corner a 3 x 3 x 3
    # cluster the fit held at the 0.1 ohm m floor (10,000 mS/m), in another one 3,000 mS/m cell
    # it did not hold.
    radius = np.sqrt(
        (((centres - [WEST + 300, SOUTH + 300, 700.0]) / [150.0, 150.0, 100.0]) ** 2).sum(axis=1)
    )
    values = factor * (1.0 + 19.0 * np.exp(-(radius**2)))
    cluster = np.array([WEST + 510.0, SOUTH + 90.0, 710.0])
    lone = np.array([WEST + 90.0, SOUTH + 510.0, 710.0])
    held = (np.abs(centres - cluster) <= 20.2).all(axis=1)
    values[held] = factor * 1.0e4
    values[np.argmin(np.linalg.norm(centres - lone, axis=1))] = factor * 3.0e3
    mesh.cell_data[field] = values
    mesh.cell_data["resistivity_at_bound"] = held.astype(float)
    mesh.cell_data["doi_dc_index"] = np.full(len(centres), 0.1)
    mesh.save(scope / "IP_3D_Chargeability_Model_v01.vtu")
    ground = lambda e, n: np.full(np.shape(e), 800.0)  # noqa: E731
    bodies.write_scope_bodies(
        centres=centres,
        widths=np.full_like(centres, 20.0),
        quantities={quantity: values},
        output_dir=scope,
        scope=scope_name,
        cell=20.0,
        epsg=EPSG,
        terrain_of=ground,
        level_unit=unit,
        contour_scale={quantity: "log10"},
        held_at_bound={quantity: ("resistivity_at_bound", held)},
    )
    shells = bodies.load_bodies(tmp_path)
    assert shells and {shell["quantity_field"] for shell in shells} == {field}
    assert {shell["unit"] for shell in shells} == {unit}
    assert all(shell["level"] < factor * 1.0e3 for shell in shells)
    legacy = [
        {k: v for k, v in shell.items() if k not in {"contour_scale", "held_at_bound_field"}}
        for shell in shells
    ]
    record_doi_levels([*shells, *legacy], magnetic=0.2, ip=0.4)
    shell_cells([*shells, *legacy], ground)

    def nearest(points, point) -> float:
        return float(np.linalg.norm(points - point, axis=1).min())

    # Every cell is inside the depth of investigation here. A shell holds the cells reaching its
    # level, the unheld lone cell among them, and leaves out the cluster its inversion held.
    for shell in shells:
        drawn = _cell_centres(shell["cell_mask"])
        assert "beyond" not in shell["cell_mask"] and shell["inside_doi_fraction"] == 1.0
        assert nearest(drawn, cluster) > 20.0 and nearest(drawn, lone) == pytest.approx(0.0)
        assert nearest(drawn, np.array([WEST + 310.0, SOUTH + 310.0, 710.0])) == pytest.approx(0)
    for shell in legacy:
        drawn = _cell_centres(shell["cell_mask"])
        assert nearest(drawn, cluster) == pytest.approx(0.0)


def test_the_view_opens_on_its_focus_area_and_lists_its_layers_by_kind(tmp_path):
    from mining_pipeline.core.datasets.scene_transport import SceneDocument
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    spec = _spec(tmp_path)
    declared = json.loads(spec.read_text(encoding="utf-8"))
    declared["focus_area"] = "Nowhere"
    spec.write_text(json.dumps(declared), encoding="utf-8")
    with pytest.raises(ValueError, match="focus_area 'Nowhere'"):
        execute(spec, tmp_path / "refused")
    declared["focus_area"] = "Block"
    declared["translations"] = {"mn": {"Block": "Талбай"}}
    spec.write_text(json.dumps(declared), encoding="utf-8")
    facts = execute(spec, tmp_path / "out", pxrf_run=_pxrf_run(tmp_path / "pxrf"))
    text = (tmp_path / "out" / facts["html"]).read_text(encoding="utf-8")
    document = SceneDocument(text)
    scene = json.loads(document.scene_json)
    assert [area["name"] for area in scene["focus_areas"]] == ["Test licence", "Block"]
    block = scene["focus_areas"][1]
    assert block["bounds"] == [WEST + 100, SOUTH + 100, WEST + 900, SOUTH + 900]
    # The page opens centred on the area, framed to it rather than to the whole view.
    assert scene["origin"][:2] == [WEST + 500, SOUTH + 500]
    assert scene["view_span_m"] == pytest.approx(800 * 1.4)
    assert scene["translations"] == {"mn": {"Block": "Талбай"}}
    assert "surfaces" not in scene
    assert {record["category"] for record in scene["textured"]} == {"geochemistry"}
    assert [overlay["category"] for overlay in scene["overlays"]] == ["context"]


def test_the_view_takes_every_joint_3d_ip_model_it_is_given(tmp_path, monkeypatch):
    """A licence with several areas of parallel lines has a joint 3-D IP model per area
    (Nudengiin Khar: Nogoon Tolgoi, Tsagaan Del, Ulaan Del); the view draws them all."""

    from mining_pipeline.engine.workflows import interpretation_scene
    from mining_pipeline.engine.workflows.adapters import interpretation_scene as adapter

    assert "ip_volume_runs" in adapter.OPERATION.input_keys
    assert "ip_volume_runs" in adapter.OPERATION.run_folder_inputs
    volumes = [tmp_path / name for name in ("nogoon-tolgoi", "tsagaan-del", "ulaan-del")]
    seen = {}

    def execute(spec, output, **inputs):
        seen.update(inputs)
        return {}

    monkeypatch.setattr(interpretation_scene, "execute", execute)
    operation = SimpleNamespace(
        source_spec=tmp_path / "scene.json",
        invocation=SimpleNamespace(parameters={}),
        operation=SimpleNamespace(id="interpretation.scene"),
        path=lambda key, optional=False: None,
        paths=lambda key: volumes if key == "ip_volume_runs" else [],
    )
    adapter._run(operation, SimpleNamespace(run_id="scene-r1"), tmp_path / "out")  # ty: ignore[invalid-argument-type]

    assert seen["ip_volume_runs"] == volumes


def test_each_kind_of_layer_is_placed_in_the_area_that_holds_it():
    from shapely.geometry import LineString, MultiPoint, Point, box

    from mining_pipeline.products.licence_scene import layer_area

    areas = [("West", box(0, 0, 100, 100)), ("East", box(100, 0, 200, 100))]
    # An IP line's declared area is taken when it is one of the view's, whatever its case;
    # otherwise the line goes with the area its trace runs furthest through.
    assert layer_area(areas, declared="east", trace=LineString([(10, 50), (90, 50)])) == "East"
    assert (
        layer_area(areas, declared="Elsewhere", trace=LineString([(40, 50), (180, 50)])) == "East"
    )
    assert layer_area(areas, trace=LineString([(300, 50), (400, 50)])) is None
    # A hole by its collar and a trench by its first point.
    assert layer_area(areas, start=Point(150, 20)) == "East"
    assert layer_area(areas, start=Point(250, 20)) is None
    # A population or a draped image only where one area holds all of it.
    assert layer_area(areas, within=MultiPoint([(10, 10), (90, 90)])) == "West"
    assert layer_area(areas, within=MultiPoint([(10, 10), (190, 90)])) is None
    assert layer_area(areas, within=box(120, 10, 180, 90)) == "East"
    assert layer_area(areas, within=None) is None
    # Outlines ask with nothing and are licence-wide; overlapping areas give a layer to the
    # first declared.
    assert layer_area(areas) is None
    overlapping = [("A", box(0, 0, 100, 100)), ("B", box(50, 0, 150, 100))]
    assert layer_area(overlapping, start=Point(75, 50)) == "A"


def _area_view(
    tmp_path: Path,
    *,
    areas: bool,
    translations: dict | None = None,
    more_magnetics: tuple[Path, ...] = (),
    collar_only: bool = False,
    **runs,
) -> tuple[dict, Path]:
    """A licence view of every kind of layer, split by ``areas`` into a North and a South area:
    a magnetic model and an IP line in the south, a second line declared for the south though
    it runs in the north, the pXRF samples, historical holes and two trenches in the north, a
    trench in the south and one in neither, and a geological map declared for the south.
    ``translations`` replace the view's, ``more_magnetics`` are magnetic runs drawn beside its
    own, ``collar_only`` adds a historical hole located with no recorded depth and ``runs``
    are further sealed runs drawn with it."""

    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.engine.workflows.interpretation_scene import execute
    from tests.test_ip_package import E0, N0, _ip_run, _polygon
    from tests.test_ip_package import EPSG as IP_EPSG
    from tests.test_ip_package import _terrain as ip_terrain
    from tests.test_scene_omf import _drill_specification, _magnetics_run
    from tests.test_scene_omf import _pxrf_run as omf_pxrf_run

    root = tmp_path / ("areas" if areas else "flat")
    root.mkdir()
    ip_terrain(root / "terrain.tif")
    _polygon(root / "licence.gpkg", (E0 - 200, N0 - 300, E0 + 700, N0 + 500))
    _polygon(root / "north.gpkg", (E0 - 200, N0 + 100, E0 + 700, N0 + 500))
    _polygon(root / "south.gpkg", (E0 - 200, N0 - 300, E0 + 700, N0 + 100))
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"unit_code": ["U01"]}, geometry=[box(E0, N0 - 250, E0 + 300, N0)], crs=f"EPSG:{IP_EPSG}"
    ).to_file(root / "south_map.gpkg", layer="geology", driver="GPKG")
    south = _ip_run(root, "L2", northing=N0 + 300)
    support = south / "TEST_Area_Phase11_IP_Line_Support_v01.json"
    record = json.loads(support.read_text(encoding="utf-8"))
    record["lines"][0]["area"] = "south"
    support.write_text(json.dumps(record), encoding="utf-8")
    pd.DataFrame(
        {
            "Нэр": ["K-9", "K-20"],
            "Эхлэл_E": [E0 + 600.0, E0 + 720.0],
            "Эхлэл_N": [N0 - 200.0, N0 - 280.0],
            "Төгсгөл_E": [E0 + 650.0, E0 + 740.0],
            "Төгсгөл_N": [N0 - 200.0, N0 - 280.0],
        }
    ).to_csv(root / "endpoints.csv", index=False, encoding="utf-8-sig")
    declared = {
        "project": "Area licence", "epsg": IP_EPSG, "terrain": "terrain.tif",
        "boundary": "licence.gpkg", "elements": ["Cu"], "margin_m": 50.0, "terrain_cells": 32,
                "standard_exceptions": {"margin_m": "a small test licence", "terrain_cells": "a small test terrain",
                                        "elements": "the test samples hold Cu alone"},
        "geology": [
            {"title": "South map", "path": "south_map.gpkg", "layer": "geology",
             "unit": "unit_code", **({"area": "South"} if areas else {})}
        ],
        "translations": translations or {"mn": {"North": "Хойд"}},
    }  # fmt: skip
    if areas:
        declared["areas"] = [
            {"name": "North", "path": "north.gpkg"},
            {"name": "South", "path": "south.gpkg"},
        ]
        declared["focus_area"] = "South"
    spec = root / "scene.json"
    spec.write_text(json.dumps(declared), encoding="utf-8")
    drill = _drill_specification(root / "drill")
    if collar_only:
        table = root / "drill" / "inputs" / "map_positions.csv"
        extra = {"hole_id": "DH-3694-5", "easting": E0 + 170.0, "northing": N0 + 220.0}
        pd.concat([pd.read_csv(table), pd.DataFrame([extra])]).to_csv(table, index=False)
    facts = execute(
        spec,
        root / "out",
        magnetics_runs=[_magnetics_run(root / "mag"), *more_magnetics],
        ip_runs=[_ip_run(root, "L1"), south],
        pxrf_run=omf_pxrf_run(root / "pxrf"),
        drill_specs=[drill],
        trenches=root / "endpoints.csv",
        **runs,
    )
    return facts, root / "out"


def test_the_view_places_every_layer_in_its_area_and_files_it_once(tmp_path):
    import warnings

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload

    facts, out = _area_view(tmp_path, areas=True)
    page = read_scene_payload(out / facts["html"])
    # The inversion goes with the area nearest its shells; a section with its line's declared
    # area, else the area its trace runs through; the samples and holes in the area holding
    # them all; the outlines and the hillshade licence-wide; the map with its declared area.
    assert {body["scope_area"] for body in page["bodies"]} == {"South"}
    sections = {
        record["name"]: record.get("area")
        for record in page["textured"]
        if record["group"].startswith("IP sections")
    }
    assert sections == {
        "L1 chargeability": "South",
        "L1 resistivity": "South",
        "L2 chargeability": "South",
        "L2 resistivity": "South",
    }
    assert {
        record.get("area")
        for record in page["textured"]
        if record["group"].startswith("Surface samples")
    } == {"North"}
    assert page["drillholes"] and {hole["area"] for hole in page["drillholes"]} == {"North"}
    # Each layer names the part of the tree it belongs in: the magnetic model's shells and the
    # declared levels it has no shell at under Magnetics, the 2.5-D sections under IP.
    assert {body["category"] for body in page["bodies"]} == {"magnetics"}
    assert {item.get("category") for item in page["absent_shells"]} <= {"magnetics"}
    assert {
        record["category"]
        for record in page["textured"]
        if record["group"].startswith("IP sections")
    } == {"ip"}
    drawn = json.loads((out / "Scene_Drill_Logs.json").read_text(encoding="utf-8"))
    assert {hole["area"] for hole in drawn["holes"]} == {"North"}
    # No image lies on the ground (the owner's decision of 9 December 2026).
    assert "surfaces" not in page
    # Each historical trench is a channel listed under the area holding its first point,
    # licence-wide where none does; the facts and the OMF file hold their centre-lines.
    trenches = {
        record["trench"]["id"]: record.get("area")
        for record in page["textured"]
        if record.get("trench", {}).get("historical")
    }
    assert trenches == {"K-1": "North", "K-9": "South", "K-20": None}
    assert {record["category"] for record in page["textured"] if "trench" in record} == {"drilling"}
    assert [overlay.get("area") for overlay in page["overlays"][:2]] == [None, None]
    assert facts["layers"]["overlays"] == ["Sub-areas", "IP lines", "Rock units · South map"]
    assert set(facts["historical"]["trenches"]) == set(trenches)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        import omf

        project = omf.OMFReader(str(out / facts["omf"])).get_project()
    (element,) = [element for element in project.elements if element.name == "Trench centre-lines"]
    written = {item.name: item.array.array for item in element.data}["label"]
    assert set(written) == set(trenches)

    browser = require_browser("the layer tree grouped by area")
    checks = r"""
(() => {
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 try{
  const state=tick=>tick.checked?'all':tick.indeterminate?'some':'none';
  const groups=c=>[...document.querySelectorAll(`#layers-${c} details.area-group`)].map(d=>[d.querySelector(':scope>summary').textContent.trim(),d.open,state(d.querySelector(':scope>summary>input'))]);
  result.tree={drilling:groups('drilling'),magnetics:groups('magnetics'),ip:groups('ip'),geochemistry:groups('geochemistry'),maps:groups('maps')};
  result.display=[...document.querySelectorAll('#layers-display input[data-ov]')].map(t=>S.overlays[+t.dataset.ov].name);
  // Every group, sub-group and list of further thresholds opens closed, the layer tree the panel
  // open, the legend and the overview map each one press of the action bar away.
  result.closed=[[...document.querySelectorAll('#hud details')].filter(d=>d.open).map(d=>d.id||d.className),panels.open,document.getElementById('legend').hidden&&document.getElementById('minimap').hidden];
  // Geophysics holds Magnetics and IP, each headed, and neither lists a layer of the other.
  result.methods=[...document.querySelectorAll('#layers-geophysics details.method-group')].map(d=>[d.id,d.querySelector(':scope>summary').textContent]);
  const category=tick=>tick.dataset.i!=null?S.bodies[+tick.dataset.i].category:S.textured[textured.find(m=>m.toggle===tick.dataset.tx).index].category;
  result.listed=Object.fromEntries(['magnetics','ip'].map(c=>[c,[...new Set([...document.querySelectorAll(`#layers-${c} input[data-i],#layers-${c} input[data-tx]`)].map(category))]]));
  // Every layer opens as it did before the tree was grouped.
  check(S.bodies.every((b,i)=>visible[i]===(b.visible_default!==false)),'a shell opens otherwise');
  check(textured.every(m=>texturedVisible[m.toggle]===(S.textured[m.index].visible_default!==false)),'a textured layer opens otherwise');
  check(S.overlays.every((o,i)=>overlayVisible[i]===(o.visible_default!==false)),'an outline opens otherwise');
  check(holes.every((_,i)=>holeAreaShown(i))&&showHoles&&!document.getElementById('hol'),'the holes open otherwise');
  // The north's drilling: its holes and its trenches switch together and come back as they were.
  const drilling=document.querySelector('#layers-drilling details.area-group'),tick=drilling.querySelector(':scope>summary>input');
  const north=holes.findIndex(o=>o.h.area==='North'&&o.path),trenches='North / K-1';
  check(drilling.querySelector(`input[data-holes="North"]`)&&drilling.querySelector(`input[data-tx="${trenches}"]`),'the north lists its holes and trenches');
  check([...drilling.querySelectorAll('.grp')].some(g=>g.textContent==='Historical trenches'),'the north heads its historical trenches');
  inspector.inspect('hole:'+north);const details=document.getElementById('feature-inspector');check(!details.hidden,'a north hole cannot be inspected');
  tick.click();
  check(!drilling.open,'ticking a group opens it');
  check(!tick.checked&&!holeAreaShown(north)&&!texturedVisible[trenches],'switching the north off leaves its holes or trenches shown');
  check(details.hidden,'the details of a hidden hole stay open');
  inspector.inspect('hole:'+north);check(details.hidden,'a hidden hole can be inspected');
  check(texturedVisible['South / K-9'],'switching the north off hides the south');
  tick.click();
  check(tick.checked&&holeAreaShown(north)&&texturedVisible[trenches],'switching the north on does not bring its layers back');
  inspector.inspect('hole:'+north);check(!details.hidden,'a shown hole cannot be inspected again');
  // The south's magnetics: off hides every shell and leaves its IP sections shown; the south's
  // IP: off hides its sections and leaves the shells shown; on, each brings back only those shown.
  const magnetics=document.querySelector('#layers-magnetics details.area-group'),geoTick=magnetics.querySelector(':scope>summary>input');
  const ipTick=document.querySelector('#layers-ip details.area-group>summary>input'),sections=textured.filter(m=>m.area==='South'&&!isTrench(m));
  // The samples open hidden; shown, they stay shown while another area's geophysics switches.
  const northSamples=[...document.querySelectorAll('input[data-tx]')].find(i=>i.dataset.tx===textured.find(m=>m.area==='North').toggle);
  check(!northSamples.checked,'the samples open shown');northSamples.click();
  // Every shell opens hidden (licence_scene.open_shells); the south's magnetics tick shows them.
  check(state(geoTick)==='none'&&S.bodies.every((_,i)=>!visible[i]),'a shell opens shown');
  geoTick.click();check(S.bodies.every((_,i)=>visible[i]),'ticking the south magnetics leaves a shell hidden');
  const now=()=>JSON.stringify([S.bodies.map((_,i)=>visible[i]),texturedVisible]),before=now();
  geoTick.click();
  check(S.bodies.every((_,i)=>!visible[i]),'switching the south magnetics off leaves a shell shown');
  check(sections.some(m=>texturedVisible[m.toggle]),'switching the south magnetics off hides its IP sections');
  check(texturedVisible[northSamples.dataset.tx],'switching the south geophysics off hides the north samples');
  geoTick.click();
  check(now()===before,'switching the south magnetics on changes what it shows');
  ipTick.click();
  check(sections.every(m=>!texturedVisible[m.toggle])&&S.bodies.some((_,i)=>visible[i]),'switching the south IP off leaves a section shown or hides a shell');
  ipTick.click();
  check(now()===before,'switching the south IP on changes what it shows');
  // A layer ticked in a group switched off turns the group on, and the group then remembers it.
  geoTick.click();const one=magnetics.querySelector('input[data-i]');one.click();
  check(state(geoTick)!=='none'&&visible[+one.dataset.i],'ticking a layer of a group switched off leaves the group off');
  geoTick.click();geoTick.click();
  check(S.bodies.filter((_,i)=>visible[i]).length===1&&visible[+one.dataset.i],'the group forgets the layer ticked in it');
  // The groups keep their names, their state and their opening in Mongolian.
  SceneI18n.set('mn');
  result.mongolian=groups('drilling');
  SceneI18n.set('en');
  result.passed=true;
 }catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='grouped';output.textContent=JSON.stringify(result);document.body.append(output);
})();
"""
    result = browser_result(
        browser,
        tmp_path,
        before_first_draw((out / facts["html"]).read_text(encoding="utf-8"), checks),
        "grouped",
        window="1200,900",
    )
    assert result.pop("passed", False), (result.get("error"), result)
    # Each category's areas in the view's order, then the licence-wide group; groups with no
    # layers are left out. Every group opens closed, the south's too though the page opens on it.
    # A group's tick is on where all its layers are shown, a dash where some are (the south's IP
    # opens with its chargeability section shown and its resistivity one hidden), off where none
    # is (the south's magnetics, every shell opening hidden). The IP
    # lines are IP's licence-wide layer; the sub-areas' outlines are listed under Display, which
    # groups nothing by area.
    assert result["tree"] == {
        "drilling": [
            ["North", False, "all"],
            ["South", False, "all"],
            ["Licence-wide", False, "all"],
        ],
        "magnetics": [["South", False, "none"]],
        "ip": [["South", False, "some"], ["Licence-wide", False, "all"]],
        "geochemistry": [["North", False, "none"]],
        "maps": [],
    }
    assert result["display"] == ["Sub-areas"]
    assert result["closed"] == [[], "layers", True]
    assert result["methods"] == [["layers-magnetics", "Magnetics"], ["layers-ip", "IP"]]
    assert result["listed"] == {"magnetics": ["magnetics"], "ip": ["ip"]}
    assert result["mongolian"] == [
        ["Хойд", False, "all"],
        ["South", False, "all"],
        ["Тусгай зөвшөөрлийн хэмжээнд", False, "all"],
    ]


def test_a_view_without_areas_lists_its_layers_as_before(tmp_path):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload

    facts, out = _area_view(tmp_path, areas=False)
    page = read_scene_payload(out / facts["html"])
    assert not any(
        "area" in record for kind in ("textured", "overlays", "drillholes") for record in page[kind]
    )
    assert not any("scope_area" in body for body in page["bodies"])
    trenches = [record for record in page["textured"] if "trench" in record]
    assert {record["trench"]["id"] for record in trenches} == {"K-1", "K-9", "K-20"}
    browser = require_browser("the layer tree without areas")
    checks = r"""
(() => {
 const result={};
 result.groups=document.querySelectorAll('details.area-group').length;
 result.holes=!!document.querySelector('#layers-drilling #hol');
 result.toggles=Object.keys(texturedVisible).sort();
 result.groupsByName=Object.keys(texturedGroups).sort();
 result.rows=[...new Set([...document.querySelectorAll('#layers-drilling input[data-tx], input[data-ov]')].map(i=>i.closest('details').id))];
 const output=document.createElement('pre');output.id='flat';output.textContent=JSON.stringify(result);document.body.append(output);
})();
"""
    result = browser_result(
        browser,
        tmp_path,
        before_first_draw((out / facts["html"]).read_text(encoding="utf-8"), checks),
        "flat",
    )
    assert result["groups"] == 0 and result["holes"]
    assert result["toggles"] == result["groupsByName"]
    # The trenches straight under Drilling, the IP lines under Geophysics, IP, and the
    # geological map's units under its own map.
    assert result["rows"] == ["layers-drilling", "layers-ip", "layers-geology-0"]


def test_a_solid_is_judged_at_the_level_its_model_s_inversion_recorded(tmp_path):
    from mining_pipeline.products.scene_models import recorded_doi_level

    scope = tmp_path / "block_B01"
    scope.mkdir()
    model = scope / "block_B01_Scalar_Susceptibility_Model_v01.vtu"
    # A model that records no level gains no solid in the view.
    assert recorded_doi_level(model, "susceptibility") is None
    (scope / "block_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "depth_of_investigation": {"threshold": 0.3},
                "mvi_depth_of_investigation": {"sensitivity": {"threshold": 0.25}},
            }
        ),
        encoding="utf-8",
    )
    assert recorded_doi_level(model, "susceptibility") == pytest.approx(0.3)
    assert recorded_doi_level(model, "mvi_amplitude") == pytest.approx(0.25)


def _chargeability_model(folder: Path, pad: float) -> list[dict]:
    """A joint 3-D IP model of 20 m cells over a 300 m square with a chargeable body in its
    middle, ``pad`` metres of padding around it outside the footprint its bodies record, and
    its fixed 10 mV/V shell. Its judged DOI index (the reference pair's) resolves every cell;
    its sensitivity index sees none of them."""

    import pyvista as pv
    from shapely.geometry import box

    from mining_pipeline.core.magnetics import bodies

    scope = folder / "inversion" / "IP_3D"
    scope.mkdir(parents=True)
    count = 15 + 2 * round(pad / 20.0)
    mesh = pv.ImageData(
        dimensions=(count + 1, count + 1, 11),
        spacing=(20.0,) * 3,
        origin=(WEST - pad, SOUTH - pad, 600.0),
    ).cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    radius = np.linalg.norm(
        (centres - [WEST + 150.0, SOUTH + 150.0, 700.0]) / [60.0, 60.0, 40.0], axis=1
    )
    charge = 2.0 + 18.0 * np.exp(-(radius**2))
    mesh.cell_data["chargeability_mv_v"] = charge
    mesh.cell_data["doi_ip_index"] = np.full(len(centres), 0.1)
    mesh.cell_data["sensitivity_doi_ip_index"] = np.full(len(centres), 0.9)
    mesh.save(scope / "IP_3D_Chargeability_Model_v01.vtu")
    (scope / "IP_3D_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {"depth_of_investigation": {"threshold": 0.4, "basis": {"ip": "reference_pair"}}}
        ),
        encoding="utf-8",
    )
    bodies.write_scope_bodies(
        centres=centres,
        widths=np.full_like(centres, 20.0),
        quantities={"chargeability": charge},
        output_dir=scope,
        scope="IP_3D",
        cell=20.0,
        epsg=EPSG,
        terrain_of=lambda e, n: np.full(np.shape(e), 800.0),
        absolute_levels_si=(10.0,),
        level_unit="mV/V",
        footprint_geometry=box(WEST, SOUTH, WEST + 300.0, SOUTH + 300.0),
        footprint_basis="the test's square",
    )
    return [
        shell
        for shell in bodies.load_bodies(folder / "inversion")
        if shell["quantity"] == "chargeability" and shell["level_kind"] == "absolute"
    ]


def test_an_ip_shell_is_judged_at_its_runs_doi_and_holds_the_same_cells_however_padded(
    tmp_path, monkeypatch
):
    """An IP shell's cells are judged against the depth of investigation its run judged the model
    by, the reference pair's index, not the sensitivity index beside it, which sees less of a
    joint model: here none of it, so read against it every cell would lie beyond. Its cells are
    the model's cells that reach its level inside the footprint its run drew within, so padding
    outside the footprint adds none."""

    import pyvista as pv

    from mining_pipeline.core.magnetics import isosurfaces
    from mining_pipeline.core.spatial.model_surfaces import read_surface
    from mining_pipeline.products import scene_solids

    ground = lambda e, n: np.full(np.shape(e), 800.0)  # noqa: E731
    # The unpadded model's grid fits under the cap of the run's finer contouring; the padded
    # one's whole grid does not.
    monkeypatch.setattr(isosurfaces, "REFINED_SAMPLES", 100_000)
    (plain,) = _chargeability_model(tmp_path / "plain", 0.0)
    (padded,) = _chargeability_model(tmp_path / "padded", 1000.0)
    record_doi_levels([plain, padded], ip=0.4)
    scene_solids.shell_cells([plain, padded], ground)

    assert plain["inside_doi_fraction"] == 1.0 and "beyond" not in plain["cell_mask"]
    assert plain["inside_doi_basis"] == "doi_ip_index at most 0.4"
    mesh = pv.read(tmp_path / "plain" / "inversion" / "IP_3D" / "IP_3D_Chargeability_Model_v01.vtu")
    centres = np.asarray(mesh.cell_centers().points)
    hot = centres[np.asarray(mesh.cell_data["chargeability_mv_v"]) >= 10.0]

    def ordered(points):
        return points[np.lexsort(np.round(points, 6).T)]

    np.testing.assert_allclose(ordered(_cell_centres(plain["cell_mask"])), ordered(hot))
    np.testing.assert_allclose(
        ordered(_cell_centres(padded["cell_mask"])), ordered(_cell_centres(plain["cell_mask"]))
    )
    # The run cuts its shells' grid to the footprint before it contours them, so its shells are
    # contoured on the same finer samples, padded or not.
    assert plain["contour_refine"] == padded["contour_refine"] == isosurfaces.CONTOUR_REFINE
    plain_shell, plain_faces = read_surface(plain["path"])
    padded_shell, padded_shell_faces = read_surface(padded["path"])
    assert len(plain_faces) == len(padded_shell_faces)
    np.testing.assert_allclose(plain_shell.min(axis=0), padded_shell.min(axis=0), atol=1.0)
    np.testing.assert_allclose(plain_shell.max(axis=0), padded_shell.max(axis=0), atol=1.0)


def test_the_view_takes_no_setting_that_would_show_or_hide_a_run_or_a_level():
    """Whether a shell is shown when the page opens is the view's one rule
    (``licence_scene.open_shells``), never a licence's setting."""

    from pydantic import ValidationError

    from mining_pipeline.engine.workflows.interpretation_scene import MagneticShell, SceneSpec

    base = {"project": "T", "epsg": 32647, "terrain": "t.tif", "boundary": "b.gpkg"}
    with pytest.raises(ValidationError):
        SceneSpec.model_validate({**base, "hidden_runs": {}})
    with pytest.raises(ValidationError):
        MagneticShell.model_validate(
            {"quantity": "susceptibility", "level_si": 0.01, "shown": False}
        )
