"""A dug trench's drone point cloud in the 3-D view (``products/scene_clouds``): lifted once to
the view's heights, refused where it does not belong, kept beside the page until its trench is
opened, and drawn in its recorded colours."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from tests.helpers import point_clouds as clouds
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.test_dug_trenches import (
    START,
    TRENCH_LOGS,
    _payload,
    _scene_spec,
    logs,
    terrain_at,
)

EPSG = 32649
BLOCK = "NU_L3_20261026_Trench-7"
TRENCH = "NK26-CH901"
#: The cloud's box about the trench, which runs east from START.
WEST, SOUTH, EAST, NORTH = START[0] - 6, START[1] - 6, START[0] + 12, START[1] + 6
FOOTPRINT = (
    f"POLYGON (({WEST} {SOUTH}, {EAST} {SOUTH}, {EAST} {NORTH}, {WEST} {NORTH}, {WEST} {SOUTH}))"
)
#: The cloud lies this far under the view's ground once lifted to it, so the ground hides it
#: unless it is cut away over the cloud.
UNDER_M = 1.0


def _cloud_run(tmp_path: Path, height, *, footprint: str = FOOTPRINT, **entry) -> Path:
    """A sealed-run folder of ``interpretation.scene-clouds`` holding one magenta cloud of block
    BLOCK over the box, at ``height(e, n)`` in its own datum."""

    from mining_pipeline.engine.workflows import scene_clouds

    folder = tmp_path / "delivery"
    # A point at the centre of each voxel of the display spacing, so each voxel keeps one.
    points = clouds.grid_points(WEST + 0.05, SOUTH + 0.05, EAST, NORTH, 0.1, height)
    file = clouds.write_cloud(
        folder / "clouds" / BLOCK / f"{BLOCK}.laz",
        points,
        np.tile((65535, 0, 65535), (len(points), 1)),
    )
    manifest = clouds.write_manifest(
        folder, [clouds.entry(folder, BLOCK, file, footprint=footprint, **entry)]
    )
    spec = clouds.cloud_spec(tmp_path, manifest, [BLOCK])
    scene_clouds.execute(spec, tmp_path / "cloud_run")
    return tmp_path / "cloud_run"


def _dug(trench: str = TRENCH, east: float = START[0]) -> list[dict]:
    return [
        {
            "trench": {
                "id": trench,
                "footprint": {
                    "line": [[east, START[1], 900.0], [east + 4, START[1], 900.0]],
                    "half_width_m": 0.25,
                },
            }
        }
    ]


def _records(run_folder: Path, dug=None, **options):
    from mining_pipeline.engine.workflows.scene_clouds import read_run
    from mining_pipeline.products.scene_clouds import TrenchCloud, cloud_records

    declared = options.pop("declared", (TrenchCloud(block_id=BLOCK, trench=TRENCH),))
    run = options.pop("run", read_run(run_folder))
    settings = {"epsg": EPSG, "vertical_datum": "EGM2008/EPSG:3855", **options}
    return cloud_records(declared, run, "clouds-r1", _dug() if dug is None else dug, **settings)


def test_the_step_to_egm2008_is_added_once_and_upward(tmp_path):
    """The run keeps the cloud's own heights; the view adds DPP's step once, upward for a step
    above nought and downward for one below; the cloud's points are not in the record's
    numbers but in parts the page reads."""

    for step in (clouds.ADD_FOR_EGM2008_M, -0.4):
        folder = tmp_path / str(step)
        run = _cloud_run(folder, lambda e, n: 950.0 + 0 * e, add_for_egm2008_m=step)
        recorded = json.loads((run / "Scene_Clouds.json").read_text(encoding="utf-8"))
        own = recorded["clouds"][0]["display"]["quantization_origin_m"][2]
        (record,), (facts,) = _records(run)
        assert record["quantization_origin_m"][2] == pytest.approx(own + step, abs=1e-9)
        lowest = record["quantization_origin_m"][2]
        assert lowest == pytest.approx(950.0 + step, abs=1e-3)
        assert facts["add_for_egm2008_m"] == step and facts["trench_overlap_m2"] == pytest.approx(
            2.0
        )
        assert record["datum"]["to"] == "EGM2008" and record["visible_default"] is False
        assert sum(part["count"] for part in record["points"]) == record["points_drawn"]


def test_a_cloud_that_does_not_belong_to_the_view_is_refused(tmp_path):
    from mining_pipeline.engine.workflows.scene_clouds import read_run
    from mining_pipeline.products.scene_clouds import TrenchCloud

    run = _cloud_run(tmp_path, lambda e, n: 950.0 + 0 * e)
    # A trench its footprint does not reach.
    with pytest.raises(ValueError, match="does not overlap"):
        _records(run, dug=_dug(east=START[0] + 100))
    # Another horizontal system than the view's.
    with pytest.raises(ValueError, match="never reprojected"):
        _records(run, epsg=32650)
    # A view whose heights are not EGM2008, or of no declared datum.
    for datum in ("Baltic 1977", None):
        with pytest.raises(ValueError, match="EGM2008"):
            _records(run, vertical_datum=datum)
    # A trench the view does not draw, a block the run did not thin.
    with pytest.raises(ValueError, match="0 times"):
        _records(run, dug=_dug(trench="OTHER"))
    with pytest.raises(ValueError, match="no cloud of block"):
        _records(run, declared=(TrenchCloud(block_id="other", trench=TRENCH),))
    # A run with nothing to draw from it, clouds with no run to draw them from.
    with pytest.raises(ValueError, match="names no cloud"):
        _records(run, declared=())
    with pytest.raises(ValueError, match="no cloud_run"):
        _records(run, run=None)
    twice = (TrenchCloud(block_id=BLOCK, trench=TRENCH), TrenchCloud(block_id="B", trench=TRENCH))
    with pytest.raises(ValueError, match="once"):
        _records(run, declared=twice)
    assert read_run(run)["clouds"][0]["block_id"] == BLOCK


def test_a_cloud_whose_manifest_is_listed_in_another_order_is_still_drawn_by_its_block(tmp_path):
    from mining_pipeline.engine.workflows import scene_clouds

    run = _cloud_run(tmp_path, lambda e, n: 950.0 + 0 * e)
    manifest = tmp_path / "delivery" / "cloud_manifest.json"
    document = json.loads(manifest.read_text(encoding="utf-8"))
    other = {**document["clouds"][0], "block_id": "earlier", "footprint_wkt": "POINT (0 0)"}
    document["clouds"].insert(0, other)
    document["checks"].insert(0, {"name": "earlier: points", "status": "fail"})
    manifest.write_text(json.dumps(document), encoding="utf-8")
    scene_clouds.execute(tmp_path / "clouds.json", tmp_path / "again")
    first, again = (
        json.loads((folder / "Scene_Clouds.json").read_text(encoding="utf-8"))["clouds"][0]
        for folder in (run, tmp_path / "again")
    )
    assert first["display"] == again["display"] and again["footprint_wkt"] == FOOTPRINT


def _view(tmp_path: Path, cloud_run: Path | None, **declared) -> tuple[dict, Path]:
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    (tmp_path / "logs").mkdir(parents=True)
    logs.cyrillic_log(tmp_path / "logs" / "a.gpkg", logs.Frame(START, 90.0, 0.5), EPSG)
    spec = _scene_spec(tmp_path, trench_logs=TRENCH_LOGS, **declared)
    terrain = Path(json.loads(spec.read_text(encoding="utf-8"))["terrain"])
    Path(f"{terrain}.terrain-source.json").write_text(
        json.dumps({"vertical_datum": "EGM2008/EPSG:3855"}), encoding="utf-8"
    )
    facts = execute(spec, tmp_path / "out", cloud_run=cloud_run)
    return facts, tmp_path / "out" / facts["html"]


def _under_the_ground(tmp_path: Path):
    """Heights in the cloud's own datum that lift to UNDER_M under the view's ground."""

    corners = [terrain_at(tmp_path, e, n) for e in (WEST, EAST) for n in (SOUTH, NORTH)]
    # The test terrain is a plane: its height anywhere in the box from its corners.
    (sw, nw, se, ne) = corners

    def height(e, n):
        u, v = (np.asarray(e) - WEST) / (EAST - WEST), (np.asarray(n) - SOUTH) / (NORTH - SOUTH)
        ground = sw * (1 - u) * (1 - v) + se * u * (1 - v) + nw * (1 - u) * v + ne * u * v
        return ground - UNDER_M - clouds.ADD_FOR_EGM2008_M

    return height


@pytest.fixture(scope="module")
def cloud_view(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("cloud_view")
    plain = tmp_path / "plain"
    _view(plain, None)
    run = _cloud_run(tmp_path / "run", _under_the_ground(plain))
    facts, page = _view(
        tmp_path / "view", run, trench_clouds=[{"block_id": BLOCK, "trench": TRENCH}]
    )
    plain_page = next((plain / "out").glob("*_3D_View.html"))
    return facts, page, plain_page, run


def test_the_view_keeps_the_cloud_beside_the_page_and_records_it(cloud_view):
    from mining_pipeline.products.scene_clouds import CLOUD_NOTE

    facts, page, plain_page, run = cloud_view
    (recorded,) = facts["trench_clouds"]
    assert recorded["block_id"] == BLOCK and recorded["trench"] == TRENCH
    assert recorded["run"] == run.name and facts["runs"]["clouds"] == run.name
    assert facts["layers"]["trench_clouds"] == 1
    scene = _payload(page)
    (cloud,) = scene["clouds"]
    assert set(cloud["points"]) == {"scene_asset"}
    assert cloud["points"]["scene_asset"]["kind"] == "point_cloud"
    assert CLOUD_NOTE in scene["scene_notes"]
    # The page grows by the cloud's record and its note, a few kilobytes, not by its points,
    # which wait in their own files.
    grown = page.stat().st_size - plain_page.stat().st_size
    assert 0 < grown < 8_000, grown
    text = page.read_text(encoding="utf-8")
    for part in [cloud["points"]["scene_asset"]]:
        held = (page.parent / part["path"]).read_text(encoding="utf-8")
        assert len(held) > 10_000 and held[60:160] not in text


def test_a_view_drawn_again_keeps_its_cloud(cloud_view, tmp_path):
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.products.scene_assets import write_scene_document

    _, page, _, _ = cloud_view
    scene = read_scene_payload(page)
    (cloud,) = scene["clouds"]
    assert isinstance(cloud["points"], list) and cloud["points"][0]["count"] > 0
    again = write_scene_document(tmp_path / "again.html", scene)
    assert read_scene_payload(again)["clouds"] == scene["clouds"]


CLOUD_CHECKS = r"""
const requested=[];
{const append=Node.prototype.appendChild;Node.prototype.appendChild=function(child){if(child&&child.tagName==='SCRIPT'&&child.src)requested.push(child.src);return append.call(this,child);};}
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 try {
  const context=canvas.getContext('webgl2');
  const cloud=S.clouds[0],files=(cloud.points.scene_asset.parts||[cloud.points.scene_asset]).map(part=>part.path);
  const fetched=()=>requested.filter(src=>files.some(file=>decodeURI(src).endsWith(file))).length;
  const settle=async()=>{for(let k=0;k<200;k++){draw();if(three.pending()===0&&(!clouds||clouds.state(0)!=='loading'))break;await sleep(50);}draw();};
  await settle();
  result.atOpen=fetched();result.layerAtOpen=clouds===null;
  // The share of the 21 by 21 pixels about a point that are the cloud's magenta.
  const pixel=(e,n,z)=>{const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   const p=project(e,n,z),cx=Math.round(p.x),cy=canvas.height-1-Math.round(p.y);let found=0;
   for(let y=cy-10;y<=cy+10;y++)for(let x=cx-10;x<=cx+10;x++){const i=4*(y*canvas.width+x);if(data[i]>200&&data[i+1]<80&&data[i+2]>200)found++;}
   return found/441;};
  // Looking straight down 3 m north of the trench, inside the cloud's footprint.
  showGround=showFloor=false;camera.orient(0,0);
  const e=START_E,n=START_N+3,z=terrainZ(e,n);
  camera.frame([e-O[0],n-O[1],(z-O[2])*vexag],12);await settle();
  result.before=pixel(e,n,z-__UNDER__);
  const index=S.textured.findIndex(t=>t.trench&&t.trench.id===cloud.trench);
  inspector.inspect('trench:'+index);await settle();
  result.afterOpen=fetched();result.state=clouds.state(0);result.drawn=pixel(e,n,z-__UNDER__);
  const panel=document.getElementById('feature-inspector'),toggle=panel.querySelector('.actions label.switch input');
  result.switchOn=toggle&&toggle.checked;result.rows=[...panel.querySelectorAll('dt')].map(term=>term.textContent);
  result.points=[...panel.querySelectorAll('dd')].map(detail=>detail.textContent).find(text=>/recorded points/.test(text));
  result.markers=[...panel.querySelectorAll('dd')].map(detail=>detail.textContent).find(text=>/control points/.test(text));
  result.tree=!!document.querySelector('#layers-drilling input[data-cloud="0"]:checked');
  const tag=SceneLink.tag('c|'+cloud.block_id);result.linked=linkState().on.includes(tag);
  toggle.click();await settle();
  result.switchedOff=!cloudShown[0];result.hidden=pixel(e,n,z-__UNDER__);result.unlinked=!linkState().on.includes(tag);
  // A link that records the cloud shown shows it again.
  applyLink({...linkState(),on:[tag]});await settle();result.restored=cloudShown[0]&&clouds.state(0)==='ready';
  result.refetched=fetched();result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='cloud-result';out.textContent=JSON.stringify(result);document.body.append(out);
},100));
"""


def test_the_cloud_is_read_when_its_trench_is_opened_and_its_switch_hides_it(cloud_view, tmp_path):
    """Nothing of the cloud is read as the page opens. Opening its trench's details reads it and
    draws it in its recorded magenta where the ground, cut away over it, would hide it; the
    details say how many points are drawn and how the cloud compares with the control points;
    its switch hides it and gives the ground back; the link records it and shows it again."""

    _, page, _, _ = cloud_view
    browser = require_browser("a dug trench's drone point cloud in the 3-D view")
    checks = (
        CLOUD_CHECKS.replace("__UNDER__", str(UNDER_M))
        .replace("START_E", str(START[0]))
        .replace("START_N", str(START[1]))
    )
    path = page.with_name("cloud.html")
    result = browser_result(
        browser,
        tmp_path,
        before_first_draw(page.read_text(encoding="utf-8"), checks),
        "cloud-result",
        window="900,700",
        budget_ms=8000,
        path=path,
        url=path.as_uri(),
    )
    assert "error" not in result, result
    assert result["atOpen"] == 0 and result["layerAtOpen"], result
    assert result["before"] == 0, result
    assert result["afterOpen"] >= 1 and result["state"] == "ready", result
    assert result["drawn"] > 0.9, result
    assert result["switchOn"] and result["tree"] and result["linked"], result
    assert {"Drone point cloud flown", "Points drawn", "Cloud heights", "Cloud source"} <= set(
        result["rows"]
    )
    assert result["points"].endswith("recorded points, one in each 10 cm cube"), result
    assert result["markers"].startswith("6 control points: the cloud lies 3.2–8.5 cm below them")
    assert (
        "median 6.1 cm below" in result["markers"]
        and "within DPP's limit of 10 cm" in result["markers"]
    )
    assert result["switchedOff"] and result["hidden"] == 0 and result["unlinked"], result
    assert result["restored"] and result["refetched"] == result["afterOpen"], result
    assert result["glError"] == 0
