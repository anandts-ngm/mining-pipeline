"""The pieces of a shell's cells in the 3-D view (the owner's request of 4 December 2026, the
cells read as inverted since the owner's decisions of 9 December 2026): each set of cells joined
through their faces is a piece, the largest first, measured on its own cells; the page names the
piece a click lands on with its length, width, thickness and depth below ground, whether the
shell is drawn as its surface or as its cells (the owner's decision of 10 December 2026), and a
deposit body's details lead with the same."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.interpretation.body_dimensions import of_cells
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_solids import PIECE_DIMENSIONS, cell_pieces
from tests.helpers.browser import (
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_node,
    viewer_scripts,
)
from tests.helpers.scenes import _scene
from tests.test_scene_below_doi import DOI_M, GROUND_M, _ground, _magnetic_shells

CELL = 20.0
ORIGIN = (1000.0, 2000.0, 0.0)
#: A block, a lone cube, and a block holding a hollow with an island inside it: (z, y, x) slices.
BLOCK = np.s_[20:24, 5:11, 5:15]
CUBE = np.s_[10:13, 30:33, 40:43]
BODY, HOLLOW, ISLAND = (
    np.s_[2:13, 18:29, 18:29],
    np.s_[4:11, 20:27, 20:27],
    np.s_[6:8, 22:25, 22:25],
)


def _flat_ground(east, north):
    return np.full(np.shape(east), 30 * CELL)


def _cells() -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """The cells a shell holds, and those of each of its pieces."""

    held = np.zeros((30, 40, 50), bool)
    for part in (BLOCK, CUBE, BODY, ISLAND):
        held[part] = True
    hollow = np.zeros(held.shape, bool)
    hollow[HOLLOW] = True
    hollow[ISLAND] = False
    held[hollow] = False
    pieces = {}
    for name, part in (("block", BLOCK), ("cube", CUBE), ("island", ISLAND)):
        mask = np.zeros(held.shape, bool)
        mask[part] = True
        pieces[name] = mask
    body = np.zeros(held.shape, bool)
    body[BODY] = True
    body[HOLLOW] = False
    pieces["body"] = body
    return held, pieces


def _centres(mask: np.ndarray) -> np.ndarray:
    k, j, i = np.nonzero(mask)
    return np.asarray(ORIGIN) + (np.column_stack((i, j, k)) + 0.5) * CELL


def test_the_pieces_are_the_cells_joined_through_faces_largest_first():
    """A hollow's cells belong to no piece, and an island inside it is a piece of its own; cells
    meeting only along an edge or at a corner are two pieces; pieces of as many cells come in the
    order of their first cell, x fastest, then y, then z, as the page scans them."""

    held, pieces = _cells()
    found = cell_pieces(held)
    order = ("body", "block", "cube", "island")
    assert [len(flat) for flat in found] == [988, 240, 27, 18]
    for flat, name in zip(found, order, strict=True):
        assert np.array_equal(flat, np.flatnonzero(pieces[name]))
    touching = np.zeros((2, 2, 3), bool)
    touching[0, 0, 0] = touching[1, 1, 1] = touching[0, 0, 2] = True
    assert [flat.tolist() for flat in cell_pieces(touching)] == [[0], [2], [10]]
    assert cell_pieces(np.zeros((2, 2, 2), bool)) == []


def test_each_piece_is_measured_on_the_cells_it_holds():
    """Each piece is measured as a body of its cells is (``body_dimensions.of_cells``)."""

    from mining_pipeline.products.scene_solids import _pieces

    held, pieces = _cells()
    record, flats = _pieces(held, (ORIGIN, CELL), _flat_ground)
    assert record["cell_m"] == CELL
    order = ("body", "block", "cube", "island")
    assert record["cells"] == [int(pieces[name].sum()) for name in order] == [988, 240, 27, 18]
    for k, name in enumerate(order):
        expected = of_cells(_centres(pieces[name]), CELL, terrain_of=_flat_ground).record()
        for field in PIECE_DIMENSIONS:
            assert record[field][k] == pytest.approx(expected[field], abs=0.05), (name, field)
    assert record["depth_to_top_m"][:2] == [340.0, 120.0]
    assert record["mean_vertical_thickness_m"][0] == pytest.approx(988 * CELL / 121, abs=0.05)
    assert len(record["characteristics"]) == len(flats) == 4
    assert "faces" not in record and "vertices" not in record


def test_a_shells_pieces_are_of_all_its_cells_inside_and_beyond_the_doi(tmp_path):
    """Each shell's pieces are measured on all its cells, nothing cut at the depth of
    investigation, so a piece reaches below it, and say what share of their cells lie inside it;
    each piece names the pieces of the model's other level it shares cells with. A certainty
    shell keeps its pieces, and the page carries them."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.products import scene_certainty, scene_compose
    from mining_pipeline.products.scene_compose import mask_cells
    from mining_pipeline.products.scene_solids import shell_cells
    from tests.test_scene_below_doi import EPSG

    shells = _magnetic_shells(tmp_path)
    certain = [{**shell, "certainty": "core", "certainty_of": "shell"} for shell in shells]
    shell_cells([*shells, *certain], _ground, magnetic=0.2)
    for shell in shells:
        pieces = shell["solid_pieces"]
        held, _, _, _ = mask_cells(shell["cell_mask"])
        assert sum(pieces["cells"]) == int(held.sum()) and pieces["cell_m"] == 20.0
        assert pieces["depth_to_base_m"][0] > GROUND_M - DOI_M
        assert 0 <= pieces["depth_to_top_m"][0] < GROUND_M - DOI_M
        share = pieces["characteristics"][0]["inside_doi_share"]
        assert share == pytest.approx(shell["inside_doi_fraction"], abs=0.001)
    low, high = (shell["solid_pieces"]["characteristics"][0]["levels"] for shell in shells)
    assert [item["level"] for item in low] == [0.02] and low[0]["pieces"] == 1
    assert [item["level"] for item in high] == [0.01] and high[0]["pieces"] == 1
    for candidate in scene_certainty.finish_certainty(certain):
        held, _, _, _ = mask_cells(candidate["cell_mask"])
        assert sum(candidate["solid_pieces"]["cells"]) == int(held.sum())
    page = scene_compose.write_scene_html(
        tmp_path / "view",
        "PIECES",
        project_name="Pieces",
        run_id="pieces",
        epsg=EPSG,
        bodies=shells,
        surface_elevation_m=GROUND_M,
        boundary=None,
        status="TEST",
    )
    records = read_scene_payload(page)["bodies"]
    assert [record["solid_pieces"]["cells"] for record in records] == [
        shell["solid_pieces"]["cells"] for shell in shells
    ]
    # Each record carries the surface the page draws beside the cells the blocks and every
    # number are read from: inside and beyond the depth of investigation, in meshoptimizer's
    # codecs, with a run of triangles for each piece.
    for record, shell in zip(records, shells, strict=True):
        assert record["cell_mask"] == shell["cell_mask"]
        assert set(record["surface"]) == {"inside", "beyond"}
        for part in record["surface"].values():
            assert part["geometry_codec"] == "meshopt"
            assert len(part["triangle_groups"]) == len(shell["solid_pieces"]["cells"])
            assert sum(part["triangle_groups"]) == part["triangle_count"] > 0


DETAILS = r"""
const assert=require('node:assert/strict');
const pieces={cell_m:10,cells:[640,48,1],depth_to_top_m:[0,20,190],depth_to_base_m:[100,60,200],
 vertical_extent_m:[100,40,10],mean_vertical_thickness_m:[100,40,10],plan_length_m:[80,40,10],plan_width_m:[80,30,10],long_axis_bearing_deg:[null,90,null]};
const agreement={members:9,level:0.01,volume_m3:1e6,core_volume_m3:3.4e5,widest_volume_m3:2e6,all_members_share:0.34,mean_agreement:0.7,basis:'model cells'};
const body={name:'mag',quantity:'susceptibility',level:0.01,unit:'SI',level_kind:'absolute',volume_m3:2e6,depth_to_top_m:12.5,scope:'mag-r1: block',
 parts:[{part:1,volume_m3:2e6,depth_to_top_m:12.5}],member_agreement:agreement,solid_pieces:pieces};
const first=SceneInspection.bodyDetails(body,32649,null,null,0);
assert.equal(first.title,'Magnetic susceptibility ≥ 0.01 SI (fixed cutoff) · Piece 1 of 3');
assert.deepEqual(first.rows,[['Type','Magnetic susceptibility'],['Threshold','0.01 SI'],['Length','80 m'],['Width','80 m'],
 ['Thickness','100 m, mean vertical'],['Depth below ground','0–100 m, top to base'],['Height','100 m'],['Volume','640,000 m³'],
 ['Measured on',"The piece's 640 model cells of 10 m"],
 ['Certainty',"All 9 ensemble inversions agree on 34 % of the whole shell's volume"]]);
assert.deepEqual(first.sections.map(s=>s.title),['How certain the body is','Size and depth','Whole shell','Model and fit','Location']);
const within=(details,title)=>Object.fromEntries(details.sections.find(s=>s.title===title).rows);
assert.deepEqual(within(first,'Whole shell'),{Volume:'2,000,000 m³','Top depth':'12.5 m',Components:'1','Pieces drawn':'3'});
assert.equal(within(first,'Size and depth')['Long-axis bearing'],'None: nearly round in plan');
assert.equal(within(SceneInspection.bodyDetails(body,32649,null,null,1),'Size and depth')['Long-axis bearing'],'90 °');
const single=SceneInspection.bodyDetails(body,32649,null,null,2);
assert.deepEqual(single.rows.find(([label])=>label==='Measured on'),['Measured on',"The piece's 1 model cells of 10 m"]);
// The whole shell is as it was, and a piece its record lacks opens the whole shell.
const whole=SceneInspection.bodyDetails(body,32649);
assert.deepEqual(whole.rows.map(r=>r[0]),['Type','Threshold','Volume','Top depth','Components','Certainty']);
assert.deepEqual(SceneInspection.bodyDetails(body,32649,null,null,7).rows,whole.rows);
// A deposit body leads with the same rows, and one of a page written before 2 December 2026,
// which records no plan dimensions, with its depth and volume.
const lead={rank:1,model:'greisen',label:'Greisen Sn-W',barren:false,bayes_factor_vs_barren:17.86,factor_text:'18',relative_weight:0.38};
const deposit={run:'r',target:'r IP3D-03',body:'IP3D-03',area:'BT-1',rank:2,ranked:20,method:'electrical',model:'m',level:12,unit:'mV/V',
 level_basis:'P90',cells:76,cell_m:25,volume_m3:1187500,depth_from_m:0,depth_to_m:76.6,vertical_extent_m:75,mean_vertical_thickness_m:46.3,
 plan_length_m:245.4,plan_width_m:166.4,long_axis_bearing_deg:160.7,leading:lead,top:lead,barren_weight:0.29,models:[lead],evidence:'positive',glow:'positive',barren_first:false};
assert.deepEqual(SceneInspection.depositEssentials(deposit).slice(4),[['Length','245 m'],['Width','166 m'],['Thickness','46 m, mean vertical'],
 ['Depth below ground','0–76.6 m, top to base'],['Height','75 m'],['Volume','1,187,500 m³']]);
const old={...deposit};for(const key of ['vertical_extent_m','mean_vertical_thickness_m','plan_length_m','plan_width_m','long_axis_bearing_deg'])delete old[key];
assert.deepEqual(SceneInspection.depositEssentials(old).slice(4),[['Depth below ground','0–76.6 m, top to base'],['Volume','1,187,500 m³']]);
// In Mongolian: no English but the data names and units.
SceneI18n.set('mn');
const english=/[A-Za-z]{3,}/;
for(const piece of [0,2]){const details=SceneInspection.bodyDetails(body,32649,null,null,piece);
 assert.ok(details.title.endsWith(`Тусдаа хэсэг ${piece+1} (3-ээс)`),details.title);
 for(const text of [...details.rows.flatMap(([label,item])=>[SceneI18n.t(label),item]),...details.sections.map(s=>SceneI18n.t(s.title)),
  ...details.sections.find(s=>s.title==='Whole shell').rows.map(([label])=>SceneI18n.t(label))])assert.ok(!english.test(text),`left in English: ${text}`);
}
for(const [label,item] of SceneInspection.depositEssentials(deposit))for(const text of [SceneI18n.t(label),item])assert.ok(!english.test(text),`left in English: ${text}`);
"""


def test_a_piece_s_details_lead_with_its_size_and_depth_in_both_languages(tmp_path):
    node = require_node("a piece's details")
    scripts = viewer_scripts("scene_inspection.js")
    run_node(node, tmp_path, scripts + DETAILS, name="pieces.cjs", timeout=20)


def _block(west, south, bottom, east, north, top, cell=10.0) -> list[list[float]]:
    return [
        [x, y, z]
        for x in np.arange(west + cell / 2, east, cell)
        for y in np.arange(south + cell / 2, north, cell)
        for z in np.arange(bottom + cell / 2, top, cell)
    ]


def _pieces_view() -> dict:
    """A magnetic shell of two pieces, a block standing at the ground (40 m) and a smaller one
    east of it, with the pieces measured on their cells; and a chargeability shell beside them,
    whose record has none. Each carries its surface (test_scene_body_surfaces.drawn_surface)."""

    from mining_pipeline.products.scene_compose import cell_record, mask_cells
    from mining_pipeline.products.scene_solids import _pieces
    from tests.test_scene_body_surfaces import drawn_surface

    scene = _scene()
    scene["drillholes"], scene["geology"] = [], []
    common = {"level_kind": "absolute", "parts": [], "scope_area": "North", "visible_default": True}
    mask = cell_record(_block(-40, -40, -60, 40, 40, 40) + _block(60, -20, -20, 90, 20, 20), 10.0)
    held, _, origin, cell = mask_cells(mask)
    pieces, _ = _pieces(held, (origin, cell), lambda e, n: np.full(np.shape(e), 40.0))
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
        "cell_mask": mask,
        "surface": drawn_surface(mask),
        "solid_pieces": pieces,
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
        "cell_mask": cell_record(_block(-90, -20, -20, -60, 20, 20), 10.0),
    }
    chargeable["surface"] = drawn_surface(chargeable["cell_mask"])
    scene["bodies"] = [magnetic, chargeable]
    return scene


CLICKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try{
  const settled=()=>new Promise(next=>{const wait=()=>{draw();if(three.pending()!==0){setTimeout(wait,20);return;}next();};wait();});
  await settled();
  showGround=showFloor=false;camera.orient(0,1.2);camera.frame([20-O[0],0-O[1],(-10-O[2])*vexag],200);
  const panel=document.getElementById('feature-inspector'),blocks=document.getElementById('body-blocks');
  const click=(e,n,z)=>{draw();const p=project(e,n,z);canvas.dispatchEvent(new MouseEvent('click',{clientX:Math.round(p.x),clientY:Math.round(p.y),bubbles:true}));
   const rows=[...panel.querySelectorAll(':scope>dl>dt')].map(dt=>[dt.textContent,dt.nextElementSibling.textContent]);
   return {key:panel.hidden?null:panel.dataset.feature,title:panel.querySelector('h2')?.textContent,rows};};
  // Show bodies as blocks, under Display, is off when the page opens: the shells are their surfaces.
  result.blocksOff=!!blocks&&!blocks.checked;
  result.big=click(0,-40,-10);result.small=click(75,-20,0);result.ip=click(-75,-20,0);
  // As blocks, the same clicks open the same pieces.
  blocks.checked=true;blocks.dispatchEvent(new Event('change'));await settled();
  result.blocks=[click(0,-40,-10).key,click(75,-20,0).key,click(-75,-20,0).key];
  blocks.checked=false;blocks.dispatchEvent(new Event('change'));await settled();
  result.actions=(click(0,-40,-10),[...panel.querySelectorAll(':scope>.actions>button')].map(b=>b.textContent));
  SceneI18n.set('mn');result.mn={title:panel.querySelector('h2').textContent,rows:[...panel.querySelectorAll(':scope>dl>dt')].map(dt=>dt.textContent)};
  result.glError=canvas.getContext('webgl2').getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='pieces-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def test_a_click_on_a_shell_opens_the_piece_under_it(tmp_path):
    browser = require_browser("a shell's pieces")
    page = before_first_draw(render_scene_html(_pieces_view()), CLICKS)
    result = browser_result(browser, tmp_path, page, "pieces-result", budget_ms=6000, timeout=120)
    assert "error" not in result, result["error"]
    assert result["glError"] == 0
    big, small = result["big"], result["small"]
    assert big["key"] == "piece:0:0" and small["key"] == "piece:0:1"
    assert big["title"].endswith("· Piece 1 of 2") and small["title"].endswith("· Piece 2 of 2")
    assert dict(big["rows"])["Length"] == "80 m" and dict(big["rows"])["Width"] == "80 m"
    assert dict(big["rows"])["Thickness"] == "100 m, mean vertical"
    assert dict(big["rows"])["Depth below ground"] == "0–100 m, top to base"
    assert dict(small["rows"])["Length"] == "40 m" and dict(small["rows"])["Width"] == "30 m"
    assert dict(small["rows"])["Depth below ground"] == "20–60 m, top to base"
    assert dict(small["rows"])["Volume"] == "48,000 m³"
    # A shell whose record has no pieces opens whole, as it did.
    assert result["ip"]["key"] == "body:1" and "Length" not in dict(result["ip"]["rows"])
    assert result["blocksOff"] and result["blocks"] == ["piece:0:0", "piece:0:1", "body:1"]
    # A piece offers to isolate its shell and to focus on it.
    assert result["actions"] == ["Isolate", "Focus"]
    assert result["mn"]["title"].endswith("Тусдаа хэсэг 1 (2-ээс)")
    assert "Урт" in result["mn"]["rows"] and "Зузаан" in result["mn"]["rows"]
