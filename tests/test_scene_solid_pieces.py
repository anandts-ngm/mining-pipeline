"""The pieces of a shell's drawn solid in the 3-D view (the owner's request of 4 December 2026):
each separate piece measured where the solid is made, on the model cells it encloses, as drawn
inside the depth of investigation; the page names the piece a click lands on with its length,
width, thickness and depth below ground, and a deposit body's details lead with the same."""

from __future__ import annotations

import json

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.core.interpretation.body_dimensions import of_cells
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_solids import PIECE_DIMENSIONS, solid_pieces
from tests.helpers.browser import (
    SRC_PRODUCTS,
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_node,
)
from tests.test_scene_below_doi import GROUND_M, _below_doi_view, _box, _ground, _magnetic_shells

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


def _grid() -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """A model at 10 inside its bodies and 0 elsewhere, with the cells each piece holds."""

    grid = np.zeros((30, 40, 50))
    for part in (BLOCK, CUBE, BODY, ISLAND):
        grid[part] = 10.0
    hollow = np.zeros(grid.shape, bool)
    hollow[HOLLOW] = True
    hollow[ISLAND] = False
    grid[hollow] = 0.0
    cells = {}
    for name, part in (("block", BLOCK), ("cube", CUBE), ("island", ISLAND)):
        mask = np.zeros(grid.shape, bool)
        mask[part] = True
        cells[name] = mask
    body = np.zeros(grid.shape, bool)
    body[BODY] = True
    body[HOLLOW] = False
    cells["body"] = body
    return grid, cells


def _centres(mask: np.ndarray) -> np.ndarray:
    k, j, i = np.nonzero(mask)
    return np.asarray(ORIGIN) + (np.column_stack((i, j, k)) + 0.5) * CELL


@pytest.mark.parametrize(("refine", "smooth"), [(1, False), (2, False), (2, True)])
def test_each_piece_of_a_solid_is_measured_on_the_cells_it_encloses(refine, smooth):
    """A solid's pieces come largest first, each measured as a body of the cells whose centres
    it encloses is (``body_dimensions.of_cells``): a hollow's cells belong to no piece and its
    inner face to the body around it, an island inside the hollow is a piece of its own. The
    surface keeps every triangle, regrouped so each piece's triangles and points run together."""

    from mining_pipeline.core.magnetics import isosurfaces

    grid, cells = _grid()
    fine, start, step = isosurfaces.contour_samples(grid, ORIGIN, CELL, refine)
    surface = isosurfaces.extract_isosurface(fine, start, step, 5.0, smooth=smooth)
    points, faces = np.asarray(surface.points, float), surface.faces.reshape(-1, 4)[:, 1:]
    (drawn, triangles), record = solid_pieces(
        (points, faces), (ORIGIN, CELL, grid.shape), _flat_ground
    )

    assert record["cell_m"] == CELL
    order = ("body", "block", "cube", "island")
    assert record["cells"] == [int(cells[name].sum()) for name in order] == [988, 240, 27, 18]
    for k, name in enumerate(order):
        expected = of_cells(_centres(cells[name]), CELL, terrain_of=_flat_ground).record()
        for field in PIECE_DIMENSIONS:
            assert record[field][k] == pytest.approx(expected[field], abs=0.05), (name, field)
    assert record["depth_to_top_m"][:2] == [340.0, 120.0]
    assert record["mean_vertical_thickness_m"][0] == pytest.approx(988 * CELL / 121, abs=0.05)
    # Every triangle is kept, and each piece's triangles use only its own run of points.
    assert sum(record["faces"]) == len(triangles) == len(faces)
    assert sum(record["vertices"]) == len(drawn) == len(points)
    before = {tuple(sorted(map(tuple, np.round(points[f], 6)))) for f in faces}
    after = {tuple(sorted(map(tuple, np.round(drawn[f], 6)))) for f in triangles}
    assert before == after
    face_end, point_end = np.cumsum(record["faces"]), np.cumsum(record["vertices"])
    for k in range(len(record["faces"])):
        run = triangles[face_end[k] - record["faces"][k] : face_end[k]]
        assert run.min() >= point_end[k] - record["vertices"][k] and run.max() < point_end[k]


def test_a_piece_too_thin_to_hold_a_cell_centre_is_listed_without_dimensions():
    tetrahedron = np.array([[5.0, 5.0, 5.0], [9.0, 5.0, 5.0], [5.0, 9.0, 5.0], [5.0, 5.0, 9.0]])
    faces = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]])
    (_, kept), record = solid_pieces(
        (tetrahedron, faces), ((0.0, 0.0, 0.0), CELL, (3, 3, 3)), _flat_ground
    )
    assert len(kept) == 4
    assert record["faces"] == [4] and record["vertices"] == [4] and record["cells"] == [0]
    assert all(record[field] == [None] for field in PIECE_DIMENSIONS)
    _, empty = solid_pieces(
        (np.zeros((0, 3)), np.zeros((0, 3), int)), ((0.0, 0.0, 0.0), CELL, (3, 3, 3)), _flat_ground
    )
    assert empty["faces"] == [] and empty["cells"] == []


def test_a_shells_pieces_are_of_its_solid_cut_at_the_depth_of_investigation(tmp_path):
    """Each shell's solid gains its pieces, measured as drawn: the solid stops at the depth of
    investigation, so its base lies there, where the run's whole shell, measured on its own
    surface (``part_metrics``), reaches deeper. A certainty shell, drawn as its solid, keeps
    them, and the page carries them beside the solid."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.products import scene_certainty, scene_compose
    from mining_pipeline.products.scene_solids import doi_solids
    from tests.test_scene_below_doi import DOI_M, EPSG

    shells = _magnetic_shells(tmp_path)
    certain = [{**shell, "certainty": "core", "certainty_of": "shell"} for shell in shells]
    doi_solids([*shells, *certain], _ground, magnetic=0.2)
    for shell in shells:
        pieces, (points, faces) = shell["solid_pieces"], shell["doi_solid"]
        assert sum(pieces["faces"]) == len(faces) and sum(pieces["vertices"]) == len(points)
        assert pieces["cells"][0] > 0 and pieces["cell_m"] == 20.0
        assert pieces["depth_to_base_m"][0] == GROUND_M - DOI_M
        assert 0 <= pieces["depth_to_top_m"][0] < pieces["depth_to_base_m"][0]
        assert max(part["depth_to_base_m"] for part in shell["parts"]) > GROUND_M - DOI_M + 20
    for candidate in scene_certainty.finish_certainty(certain):
        assert sum(candidate["solid_pieces"]["faces"]) == len(candidate["surface"][1])
    page = scene_compose.write_scene_html(
        tmp_path / "view",
        "PIECES",
        project_name="Pieces",
        run_id="pieces",
        epsg=EPSG,
        bodies=shells,
        surface_rgb=None,
        surface_extent=None,
        surface_elevation_m=GROUND_M,
        boundary=None,
        status="TEST",
    )
    records = read_scene_payload(page)["bodies"]
    assert [record["solid_pieces"] for record in records] == [
        json.loads(json.dumps(shell["solid_pieces"])) for shell in shells
    ]


DETAILS = r"""
const assert=require('node:assert/strict');
const pieces={cell_m:10,faces:[12,12,4],vertices:[8,8,4],cells:[640,48,0],depth_to_top_m:[0,20,null],depth_to_base_m:[100,60,null],
 vertical_extent_m:[100,40,null],mean_vertical_thickness_m:[100,40,null],plan_length_m:[80,40,null],plan_width_m:[80,30,null],long_axis_bearing_deg:[null,90,null]};
const agreement={members:9,level:0.01,volume_m3:1e6,core_volume_m3:3.4e5,widest_volume_m3:2e6,all_members_share:0.34,mean_agreement:0.7,basis:'model cells'};
const body={name:'mag',quantity:'susceptibility',level:0.01,unit:'SI',level_kind:'absolute',volume_m3:2e6,depth_to_top_m:12.5,scope:'mag-r1: block',
 parts:[{part:1,volume_m3:2e6,depth_to_top_m:12.5}],member_agreement:agreement,solid_pieces:pieces};
const first=SceneInspection.bodyDetails(body,32649,null,null,0);
assert.equal(first.title,'Magnetic susceptibility ≥ 0.01 SI (fixed cutoff) · Piece 1 of 3');
assert.deepEqual(first.rows,[['Type','Magnetic susceptibility'],['Threshold','0.01 SI'],['Length','80 m'],['Width','80 m'],
 ['Thickness','100 m, mean vertical'],['Depth below ground','0–100 m, top to base'],['Height','100 m'],['Volume','640,000 m³'],
 ['Measured on','The 640 model cells of 10 m whose centres the piece encloses, as drawn inside the depth of investigation'],
 ['Certainty',"All 9 ensemble inversions agree on 34 % of the whole shell's volume"]]);
assert.deepEqual(first.sections.map(s=>s.title),['How certain the body is','Size and depth','Whole shell','Model and fit','Location']);
const within=(details,title)=>Object.fromEntries(details.sections.find(s=>s.title===title).rows);
assert.deepEqual(within(first,'Whole shell'),{Volume:'2,000,000 m³','Top depth':'12.5 m',Components:'1','Pieces drawn':'3'});
assert.equal(within(first,'Size and depth')['Long-axis bearing'],'None: nearly round in plan');
assert.equal(within(SceneInspection.bodyDetails(body,32649,null,null,1),'Size and depth')['Long-axis bearing'],'90 °');
const sliver=SceneInspection.bodyDetails(body,32649,null,null,2);
assert.deepEqual(sliver.rows.slice(2,3),[['Size','Not measured: the piece is thinner than a model cell and encloses no cell\'s centre']]);
assert.ok(!sliver.sections.some(s=>s.title==='Size and depth'));
// The whole shell is as it was, and a piece its record lacks opens the whole shell.
const whole=SceneInspection.bodyDetails(body,32649);
assert.deepEqual(whole.rows.map(r=>r[0]),['Type','Threshold','Volume','Top depth','Components','Certainty']);
assert.deepEqual(SceneInspection.bodyDetails(body,32649,null,null,7).rows,whole.rows);
// The piece a point lies on: two closed boxes and a sliver, their triangles in the order the
// pieces count them, and a point on each face of the first two.
const box=(x0,y0,z0,x1,y1,z1)=>[[x0,y0,z0],[x1,y0,z0],[x0,y1,z0],[x1,y1,z0],[x0,y0,z1],[x1,y0,z1],[x0,y1,z1],[x1,y1,z1]];
const cube=[[0,2,1],[1,2,3],[4,5,6],[5,7,6],[0,1,4],[1,5,4],[2,6,3],[3,6,7],[0,4,2],[2,4,6],[1,3,5],[3,7,5]];
const points=[...box(-40,-40,-60,40,40,40),...box(60,-20,-20,90,20,20),[0,0,-200],[1,0,-200],[0,1,-200],[0,0,-199]];
const faces=[...cube.flat(),...cube.flat().map(i=>i+8),...[[0,2,1],[0,1,3],[0,3,2],[1,2,3]].flat().map(i=>i+16)];
const vertices=points.flat();
assert.equal(SceneInspection.pieceAt(vertices,faces,pieces,[0,-40,-10]),0);
assert.equal(SceneInspection.pieceAt(vertices,faces,pieces,[40,0,0]),0);
assert.equal(SceneInspection.pieceAt(vertices,faces,pieces,[75,-20.5,0]),1);
assert.equal(SceneInspection.pieceAt(vertices,faces,pieces,[60,0,1]),1);
assert.equal(SceneInspection.pieceAt(vertices,faces,pieces,[0.2,0.2,-199.9]),2);
assert.equal(SceneInspection.pieceAt(vertices,faces.slice(3),pieces,[0,-40,-10]),null);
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
    scripts = "".join(
        (SRC_PRODUCTS / "viewer" / name).read_text(encoding="utf-8")
        for name in ("scene_i18n.js", "scene_inspection.js")
    )
    run_node(node, tmp_path, scripts + DETAILS, name="pieces.cjs", timeout=20)


def _pieces_view() -> dict:
    """The fixture's magnetic shell drawn as a solid of two pieces, a block standing at the
    ground and a smaller one east of it, with the pieces the solid's maker records; and its
    chargeability shell, whose record has none."""

    scene = _below_doi_view(beyond=False)
    big, small = _box(-40, -40, -60, 40, 40, 40), _box(60, -20, -20, 90, 20, 20)
    surface = (np.vstack((big[0], small[0])), np.vstack((big[1], small[1] + len(big[0]))))
    solid, pieces = solid_pieces(
        surface,
        ((-100.0, -100.0, -100.0), 10.0, (20, 20, 20)),
        lambda e, n: np.full(np.shape(e), 40.0),
    )
    scene["bodies"][0] |= {"doi_solid": encode_display_surface(*solid), "solid_pieces": pieces}
    # The IP shell steps aside so each block of the magnetic solid is clicked on its own.
    scene["bodies"][1] |= encode_display_surface(*_box(-90, -20, -20, -60, 20, 20))
    scene["bodies"][1].pop("doi_solid")
    return scene


CLICKS = r"""
window.addEventListener('load',()=>setTimeout(()=>{
 const result={};
 try{
  showGround=showFloor=false;camera.orient(0,1.2);camera.frame([20-O[0],0-O[1],(-10-O[2])*vexag],200);
  const panel=document.getElementById('feature-inspector');
  const click=(e,n,z)=>{draw();const p=project(e,n,z);canvas.dispatchEvent(new MouseEvent('click',{clientX:Math.round(p.x),clientY:Math.round(p.y),bubbles:true}));
   const rows=[...panel.querySelectorAll(':scope>dl>dt')].map(dt=>[dt.textContent,dt.nextElementSibling.textContent]);
   return {key:panel.hidden?null:panel.dataset.feature,title:panel.querySelector('h2')?.textContent,rows};};
  result.big=click(0,-40,-10);result.small=click(75,-20,0);result.ip=click(-75,-20,0);
  result.actions=(click(0,-40,-10),[...panel.querySelectorAll(':scope>.actions>button')].map(b=>b.textContent));
  SceneI18n.set('mn');result.mn={title:panel.querySelector('h2').textContent,rows:[...panel.querySelectorAll(':scope>dl>dt')].map(dt=>dt.textContent)};
  result.glError=gl.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 const out=document.createElement('pre');out.id='pieces-result';out.textContent=JSON.stringify(result);document.body.append(out);
},300));
"""


def test_a_click_on_a_shell_opens_the_piece_under_it(tmp_path):
    browser = require_browser("a shell's pieces")
    page = before_first_draw(render_scene_html(_pieces_view()), CLICKS)
    result = browser_result(
        browser, tmp_path, page, "pieces-result", budget_ms=6000, timeout=120, engine="webgl"
    )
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
    # A piece offers to isolate its shell.
    assert result["actions"] == ["Isolate"]
    assert result["mn"]["title"].endswith("Тусдаа хэсэг 1 (2-ээс)")
    assert "Урт" in result["mn"]["rows"] and "Зузаан" in result["mn"]["rows"]
