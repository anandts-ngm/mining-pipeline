"""A magnetic model below its depth of investigation in the 3-D view (the owner's decision of
4 December 2026): its solids stop at the depth of investigation and nothing drawn is faint, the
legend says what the model holds below the solids, and a switch, off when the page opens, draws
each magnetic shell's part beyond the depth of investigation solid in its shell's colour,
dotted."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene, assert_same_surface
from tests.test_scene_outlines import _cube

EPSG = 32649
WEST, SOUTH = 683_000.0, 5_452_000.0
GROUND_M = 800.0
#: The data resolve the fixture's ground above this elevation only.
DOI_M = 720.0


def _ground(east, north):
    return np.full(np.shape(east), GROUND_M)


def _magnetic_shells(tmp_path: Path) -> list[dict]:
    """The 0.01 and 0.02 SI shells of a susceptible blob centred at the depth of investigation,
    each about half inside it and half beyond, from a model on 20 m cells whose index judges
    the cells centred above 720 m resolved."""

    import pyvista as pv

    from mining_pipeline.products.licence_scene import model_shells

    scope = tmp_path / "block_GROUND_B01"
    scope.mkdir()
    grid = pv.ImageData(
        dimensions=(21, 21, 11), spacing=(20.0, 20.0, 20.0), origin=(WEST, SOUTH, 600.0)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(-(((centres - [WEST + 200, SOUTH + 200, DOI_M]) / 80.0) ** 2).sum(axis=1))
    mesh.cell_data["susceptibility_si"] = 0.001 + 0.05 * blob
    mesh.cell_data["sensitivity_doi_index"] = np.where(centres[:, 2] > DOI_M, 0.1, 0.6)
    mesh.save(scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu")
    return model_shells(scope, tmp_path / "shells", _ground, EPSG, levels_si=(0.01, 0.02))


def _closed(surface: tuple[np.ndarray, np.ndarray]) -> bool:
    import pyvista as pv

    points, faces = surface
    mesh = pv.PolyData(points, np.column_stack((np.full(len(faces), 3), faces)).ravel())
    return len(faces) > 0 and mesh.n_open_edges == 0


@pytest.mark.parametrize(
    ("cut", "refined"), [("cells", True), ("cells", False), ("interpolated", True)]
)
def test_a_magnetic_shells_part_beyond_the_depth_of_investigation_meets_its_solid(
    tmp_path, monkeypatch, cut, refined
):
    """Each shell gains, beside its solid, its part beyond the depth of investigation: a closed
    surface from the solid's foot down to where the run's shell closes, meeting the solid
    without a gap, whether contoured on finer samples, on the cells themselves (a grid too large
    to refine, where each would otherwise close near the middle of its own last cell, a cell
    short of the other) or cut between the samples."""

    from mining_pipeline.core.magnetics import isosurfaces
    from mining_pipeline.core.spatial.model_surfaces import read_surface
    from mining_pipeline.products import scene_solids
    from mining_pipeline.products.licence_scene import MAGNETIC_QUANTITIES

    if not refined:
        monkeypatch.setattr(isosurfaces, "REFINED_SAMPLES", 0)
    shells = _magnetic_shells(tmp_path)
    scene_solids.doi_solids(shells, _ground, magnetic=0.2, cut=cut, beyond=MAGNETIC_QUANTITIES)
    for shell in shells:
        solid, beyond = shell["doi_solid"], shell["beyond_doi"]
        assert _closed(solid) and _closed(beyond)
        assert shell["beyond_doi_basis"] == "sensitivity_doi_index > 0.2"
        foot, top = solid[0][:, 2].min(), beyond[0][:, 2].max()
        # The solid stands on the resolved ground and the part beyond below it, the two meeting
        # at the depth of investigation with neither a gap nor more than a sliver of overlap.
        assert DOI_M - 15.0 < foot < DOI_M + 15.0
        assert foot - 0.5 <= top <= foot + 2.0
        # Together they are the run's shell: the part beyond reaches as deep as it does.
        whole, _ = read_surface(shell["path"])
        bottom = beyond[0][:, 2].min()
        assert bottom < foot - 40.0
        assert abs(bottom - whole[:, 2].min()) < 1.0


def test_only_a_magnetic_shell_reaching_below_its_depth_of_investigation_gains_a_part_beyond(
    tmp_path,
):
    """A shell of a quantity not asked for gains no part beyond, nor does a certainty extent,
    which is of the ground inside the depth of investigation, nor a shell its model resolves
    throughout; each still gains its solid."""

    from mining_pipeline.products.licence_scene import MAGNETIC_QUANTITIES
    from mining_pipeline.products.scene_solids import doi_solids

    shells = _magnetic_shells(tmp_path)
    unasked = [dict(shell) for shell in shells]
    doi_solids(unasked, _ground, magnetic=0.2)
    other = [dict(shell) for shell in shells]
    doi_solids(other, _ground, magnetic=0.2, beyond=("chargeability",))
    certain: list[dict] = [{**shell, "certainty": "core"} for shell in shells]
    doi_solids(certain, _ground, magnetic=0.2, beyond=MAGNETIC_QUANTITIES)
    # Judged at 0.7 every cell of the model is resolved.
    resolved = [dict(shell) for shell in shells]
    doi_solids(resolved, _ground, magnetic=0.7, beyond=MAGNETIC_QUANTITIES)
    for shell in (*unasked, *other, *certain, *resolved):
        assert _closed(shell["doi_solid"])
        assert "beyond_doi" not in shell and "beyond_doi_basis" not in shell


def test_the_page_carries_the_part_beyond_and_keeps_a_hidden_shells_beside_it(tmp_path):
    """The page's record of a shell holds its part beyond, shifted with it, and the index and
    level it lies beyond; a shell that opens hidden keeps the part in its geometry file beside
    the page with its other surfaces, and the page reads it back whole."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.core.datasets.scientific_scene import decode_display_surface
    from mining_pipeline.products import scene_compose
    from mining_pipeline.products.licence_scene import MAGNETIC_QUANTITIES
    from mining_pipeline.products.scene_assets import write_scene_document
    from mining_pipeline.products.scene_solids import doi_solids

    shells = _magnetic_shells(tmp_path)
    doi_solids(shells, _ground, magnetic=0.2, beyond=MAGNETIC_QUANTITIES)
    shells[0]["visible_default"] = True
    shells[1] |= {"visible_default": False, "elevation_shift_m": 5.0}
    page = scene_compose.write_scene_html(
        tmp_path / "view",
        "BELOW",
        project_name="Below the depth of investigation",
        run_id="below-doi",
        epsg=EPSG,
        bodies=shells,
        surface_rgb=None,
        surface_extent=None,
        surface_elevation_m=GROUND_M,
        boundary=None,
        status="TEST",
    )
    scene = read_scene_payload(page)
    for shell, record in zip(shells, scene["bodies"], strict=True):
        assert record["beyond_doi_basis"] == "sensitivity_doi_index > 0.2"
        points, faces = decode_display_surface(record["beyond_doi"])
        expected_points, expected_faces = shell["beyond_doi"]
        shift = float(shell.get("elevation_shift_m", 0.0))
        shifted = expected_points + [0.0, 0.0, shift]
        assert_same_surface(points, faces, shifted, expected_faces, atol=0.01)
    beside = tmp_path / "beside" / "scene.html"
    beside.parent.mkdir()
    write_scene_document(beside, scene, asset_threshold_bytes=0)
    hidden = read_scene_payload(beside, hydrate=False)["bodies"][1]
    assert "beyond_doi" not in hidden
    assert "beyond_doi" in hidden["geometry"]["scene_asset"]["fields"]
    assert hidden["beyond_doi_basis"] == "sensitivity_doi_index > 0.2"
    assert read_scene_payload(beside) == scene


def _box(west, south, bottom, east, north, top):
    corners, faces = _cube((0.0, 0.0, 0.0), 1.0)
    low, high = np.array([west, south, bottom]), np.array([east, north, top])
    return low + (corners + 1.0) / 2.0 * (high - low), faces


def _below_doi_view(*, beyond: bool = True) -> dict:
    """One magnetic shell drawn as its solid above the depth of investigation at 0 m, its part
    beyond reaching 60 m below it (where ``beyond``), and a chargeability shell of an IP model
    beside it, which has no part beyond."""

    scene = _scene()
    scene["drillholes"] = []
    scene["geology"] = []
    common = {"level_kind": "absolute", "parts": [], "scope_area": "North", "visible_default": True}
    magnetic = {
        **common,
        "name": "Susceptibility 0.01",
        "quantity": "susceptibility",
        "level": 0.01,
        "unit": "SI",
        "category": "magnetics",
        "scope": "mag-r1: block_GROUND_A",
        "scope_method": "ground magnetics",
        "colour": [0.85, 0.13, 0.13],
        "leading": True,
        **encode_display_surface(*_box(-40, -40, -60, 40, 40, 40)),
        "doi_solid": encode_display_surface(*_box(-40, -40, 0, 40, 40, 40)),
        "inside_doi_fraction": 0.4,
        "inside_doi_basis": "sensitivity_doi_index at most 0.2",
    }
    if beyond:
        magnetic |= {
            "beyond_doi": encode_display_surface(*_box(-40, -40, -60, 40, 40, 0)),
            "beyond_doi_basis": "sensitivity_doi_index > 0.2",
        }
    chargeable = {
        **common,
        "name": "Chargeability 12.5",
        "quantity": "chargeability",
        "level": 12.5,
        "unit": "mV/V",
        "category": "ip",
        "scope": "ip-r1: IP_3D",
        "scope_method": "3-D IP",
        "colour": [0.97, 0.88, 0.15],
        "leading": True,
        **encode_display_surface(*_box(60, -20, -20, 90, 20, 20)),
        "doi_solid": encode_display_surface(*_box(60, -20, -20, 90, 20, 20)),
        "inside_doi_fraction": 1.0,
        "inside_doi_basis": "doi_ip_index at most 0.4",
    }
    scene["bodies"] = [magnetic, chargeable]
    return scene


CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try{
  showGround=showFloor=false;camera.orient(0,1.2);camera.frame([0-O[0],0-O[1],(-10-O[2])*vexag],160);
  const legend=()=>{updateLegend();return document.getElementById('legend-body').textContent;};
  const box=()=>document.getElementById('beyond-doi');
  result.opening={switch:box()?box().checked:null,shown:showBeyond,legend:legend()};
  const context=canvas.getContext('webgl2');
  if(!box()){result.glError=context.getError();return;}
  // The pixels of the front of the part beyond, and the same pixels with its dots held off.
  const W=canvas.width,H=canvas.height;
  const pixels=()=>{draw();const data=new Uint8Array(W*H*4);context.readPixels(0,0,W,H,context.RGBA,context.UNSIGNED_BYTE,data);return data;};
  const at=(e,n,z)=>{draw();const p=project(e,n,z);return [Math.round(p.x),Math.round(p.y)];};
  const pick=(e,n,z)=>{const [x,y]=at(e,n,z);return inspector.pick(x,y)?.key??null;};
  // Two pixels in from its edges, which the canvas's multisampling blends with what lies beside.
  const front=()=>{const [x0,y0]=at(-30,-40,-10),[x1,y1]=at(30,-40,-50),list=[];
   for(let y=Math.min(y0,y1)+2;y<=Math.max(y0,y1)-2;y++)for(let x=Math.min(x0,x1)+2;x<=Math.max(x0,x1)-2;x++)list.push(4*((H-1-y)*W+x));return list;};
  const off=pixels();result.pickedOff=[pick(0,-40,-30),pick(0,-40,20)];
  box().click();
  result.ticked={shown:showBeyond,drawn:beyondShown(0),ip:beyondShown(1),legend:legend()};
  const dotted=pixels(),area=front();
  const luminance=i=>dotted[i]+dotted[i+1]+dotted[i+2];
  // Where the part beyond is drawn now, and nothing was before: the red of its shell, plain or
  // darkened by a dot.
  const changed=i=>Math.abs(dotted[i]-off[i])+Math.abs(dotted[i+1]-off[i+1])+Math.abs(dotted[i+2]-off[i+2]);
  const drawn=area.filter(i=>changed(i)>40&&dotted[i]>2*dotted[i+1]);
  result.drawn=drawn.length/area.length;
  // Its plain colour, that of its brightest quarter, the dots being darker; the dots, the pixels
  // darker than it by more than shading across a flat face makes, and how dark they are.
  const bright=drawn.map(luminance).sort((a,b)=>a-b)[Math.floor(0.75*drawn.length)]??0;
  const lit=drawn.filter(i=>luminance(i)>=0.95*bright);
  const plain=[0,1,2].map(k=>lit.reduce((sum,i)=>sum+dotted[i+k],0)/Math.max(1,lit.length));
  const dots=drawn.filter(i=>luminance(i)<0.85*bright);
  result.dots=dots.length/area.length;
  result.ratio=[0,1,2].map(k=>dots.reduce((sum,i)=>sum+dotted[i+k],0)/Math.max(1,dots.length)/Math.max(1,plain[k]));
  result.hue=dots.length?(()=>{const i=dots[0];return [plain[0]>plain[1]&&plain[0]>plain[2],dotted[i]>dotted[i+1]&&dotted[i]>dotted[i+2]];})():null;
  result.pickedOn=[pick(0,-40,-30),pick(0,-40,20)];
  inspector.inspect('beyond:0');result.details=document.getElementById('feature-inspector').textContent;
  SceneI18n.set('mn');result.mn={switch:box().parentElement.textContent.trim(),legend:legend()};SceneI18n.set('en');
  // The snapshot's legend names the dotted part in one entry, its words wrapped over the
  // entry's lines and read back joined.
  const shot=[];const fill=CanvasRenderingContext2D.prototype.fillText;
  CanvasRenderingContext2D.prototype.fillText=function(text,...rest){shot.push(String(text));return fill.call(this,text,...rest);};
  const taken=new Promise(resolve=>{HTMLAnchorElement.prototype.click=()=>resolve();});
  document.getElementById('tool-snapshot').click();await taken;
  result.snapshot=shot.join(' ').split("Dotted, in its shell's colour: below the depth of investigation, not a body").length-1;
  box().click();result.unticked={shown:showBeyond,picked:pick(0,-40,-30)};
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 finally{const out=document.createElement('pre');out.id='below-doi-result';out.textContent=JSON.stringify(result);document.body.append(out);}
},300));
"""

NOTE = (
    "The magnetic solids stop at their model's depth of investigation. Below it the model also "
    "holds susceptibility above the shell's level, which the readings constrain too weakly to "
    "draw as a body."
)
HINT = (
    "Show the magnetic models below their depth of investigation, under Geophysics, draws it "
    "dotted."
)
DOTTED = "Dotted, in its shell's colour: below the depth of investigation, not a body"


def test_the_part_below_the_depth_of_investigation_is_drawn_dotted_on_demand(tmp_path):
    browser = require_browser("a magnetic model below its depth of investigation")
    page = before_first_draw(render_scene_html(_below_doi_view()), CHECKS)
    result = browser_result(
        browser, tmp_path, page, "below-doi-result", budget_ms=6000, timeout=120
    )
    assert "error" not in result, result["error"]
    assert result["glError"] == 0
    # The page opens with the switch off and the part beyond undrawn: the legend says where the
    # solids stop, what the model holds below them and how to draw it.
    opening = result["opening"]
    assert opening["switch"] is False and opening["shown"] is False
    assert "Depth of investigation" in opening["legend"]
    assert NOTE in opening["legend"] and HINT in opening["legend"]
    assert DOTTED not in opening["legend"]
    assert result["pickedOff"] == [None, "body:0"]
    # Switched on, the magnetic shell's part is drawn and the IP shell has none; the legend
    # shows its dotted swatch in place of the hint.
    ticked = result["ticked"]
    assert (ticked["shown"], ticked["drawn"], ticked["ip"]) == (True, True, False)
    assert NOTE in ticked["legend"] and DOTTED in ticked["legend"]
    assert HINT not in ticked["legend"]
    # Solid in its shell's colour: the whole front of the part is drawn, its dots a darker shade
    # of the same red on a minority of it.
    assert result["drawn"] > 0.95, result
    assert 0.02 < result["dots"] < 0.5, result
    assert all(0.35 < ratio < 0.85 for ratio in result["ratio"]), result
    assert result["hue"] == [True, True]
    # It is picked as the shell's part below the depth of investigation, the solid as the shell.
    assert result["pickedOn"] == ["beyond:0", "body:0"]
    assert result["details"].startswith(
        "Magnetic susceptibility ≥ 0.01 SI (fixed cutoff) · below the depth of investigation"
    )
    assert (
        "Dotted, below the depth of investigation (sensitivity_doi_index > 0.2)"
        in (result["details"])
    )
    assert (
        result["mn"]["switch"] == "Соронзон загваруудыг судалгааны гүнээсээ доош харуулах (цэгтэй)"
    )
    assert "Судалгааны гүн" in result["mn"]["legend"]
    assert "Биетийнхээ өнгөөр, цэгтэй: судалгааны гүнээс доош, биет биш" in result["mn"]["legend"]
    assert result["snapshot"] == 1
    assert result["unticked"] == {"shown": False, "picked": None}


def test_a_view_without_parts_beyond_has_the_note_and_no_switch(tmp_path):
    browser = require_browser("a magnetic model below its depth of investigation")
    page = before_first_draw(render_scene_html(_below_doi_view(beyond=False)), CHECKS)
    result = browser_result(
        browser, tmp_path, page, "below-doi-result", budget_ms=4000, timeout=120
    )
    assert "error" not in result, result["error"]
    assert result["glError"] == 0
    opening = result["opening"]
    assert opening["switch"] is None and opening["shown"] is False
    assert NOTE in opening["legend"]
    assert HINT not in opening["legend"] and DOTTED not in opening["legend"]
