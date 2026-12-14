"""Sections through a 3-D model and the model drawn whole at a cutoff in the licence view
(``scene_section``, ``scene_volume``), both from the model's own cells as the view carries them
(``scene_model_cells``): a section draws at each point the value of the cell holding it, over
the cells the package draws, nothing between the cells' centres, its line of the depth of
investigation the step between the resolved cells and the rest and the cells beyond drawn faint;
a volume is the model's cells at or above the cutoff, each at its own size, those beyond the
depth of investigation faint; both open on the model's own stretch."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.ip.package import read_runs, read_volumes
from mining_pipeline.products.ip_section_display import line_section, volume_section
from mining_pipeline.products.scene_model_cells import model_cells
from tests.helpers.browser import require_node, run_node
from tests.helpers.scenes import record_doi_levels
from tests.test_ip_package import E0, EPSG, GROUND, N0, _ip_run, _volume_run
from tests.test_scene_cell_bodies import cell_scripts

#: The model's octree, offset from the section's display grid so that no pixel lies on a cell's
#: face, where which of two cells holds it would be a matter of rounding.
LOW = np.array([E0 - 98.9, N0 - 98.7, 700.7])
#: The line runs east from (E0, LINE_N), inside a row of the model's cells.
LINE_N = N0 + 7.3


def _octree_boxes() -> tuple[np.ndarray, np.ndarray]:
    """50 m cells over 800 m by 200 m by 300 m, but for 25 m cells between 200 and 400 m east of
    its west edge in its upper half, so cells of two sizes meet across faces, edges and corners
    under the line."""

    coarse = np.stack(
        np.meshgrid(np.arange(0, 800, 50), np.arange(0, 200, 50), np.arange(0, 300, 50)), -1
    ).reshape(-1, 3)
    refined = (coarse[:, 0] >= 200) & (coarse[:, 0] < 400) & (coarse[:, 2] >= 150)
    fine = np.stack(
        np.meshgrid(np.arange(200, 400, 25), np.arange(0, 200, 25), np.arange(150, 300, 25)), -1
    ).reshape(-1, 3)
    low = np.r_[coarse[~refined], fine].astype(float) + LOW
    side = np.r_[np.full(int((~refined).sum()), 50.0), np.full(len(fine), 25.0)]
    return low, low + side[:, None]


def _joint_model(path: Path, *, stepped: bool = False) -> None:
    """A joint 3-D model whose chargeability, from 2 to 10 mV/V, and resistivity vary along,
    across and down the line, written over the volume run's own model, resolved above 850 m;
    ``stepped``, 50 m deeper between 300 and 500 m east of E0, and with the cells at the ground
    between 600 and 650 m east unresolved over resolved ones."""

    import pyvista as pv

    low, high = _octree_boxes()
    corners = np.array([[x, y, z] for z in (0, 1) for y in (0, 1) for x in (0, 1)], dtype=float)
    points = (low[:, None, :] + corners[None] * (high - low)[:, None, :]).reshape(-1, 3)
    cells = np.column_stack((np.full(len(low), 8), np.arange(8 * len(low)).reshape(-1, 8)))
    grid = pv.UnstructuredGrid(cells.ravel(), np.full(len(low), pv.CellType.VOXEL), points)
    centres = (low + high) / 2.0
    east, north, z = (centres - [E0, N0, 0.0]).T
    grid.cell_data["chargeability_mv_v"] = (
        2.0
        + 7.6 * np.exp(-(((east - 260.0) / 90.0) ** 2 + ((z - 900.0) / 70.0) ** 2))
        + 0.002 * (north + 100.0)
    )
    grid.cell_data["resistivity_ohm_m"] = 10.0 ** (1.6 + east / 400.0 + (z - 700.0) / 600.0)
    face = np.where(stepped & (east >= 300.0) & (east < 500.0), 800.0, 850.0)
    resolved = (centres[:, 2] > face) & ~(stepped & (east >= 600.0) & (east < 650.0) & (z > 950.0))
    for name in ("sensitivity_doi_ip_index", "sensitivity_doi_dc_index"):
        grid.cell_data[name] = np.where(resolved, 0.1, 0.9)
    grid.save(path)


def _ground(east, north):
    return np.full(np.shape(east), GROUND)


def _models(model: Path) -> list[dict]:
    footprint = f"POLYGON(({E0 - 200} {N0 - 200}, {E0 + 900} {N0 - 200}, {E0 + 900} {N0 + 200}, {E0 - 200} {N0 + 200}, {E0 - 200} {N0 - 200}))"
    common = {
        "authoritative_vtu": {"path": str(model)},
        "core_depth_m": 400.0,
        "footprint_wkt": footprint,
    }
    shells = [
        {**common, "scope": "ip-3d: IP_3D", "quantity": "chargeability", "level": 5.0, "unit": "mV/V"},
        {**common, "scope": "ip-3d: IP_3D_Resistors", "quantity": "resistivity", "level": 900.0, "unit": "ohm-m"},
    ]  # fmt: skip
    record_doi_levels(shells, ip=0.4)
    return model_cells(shells, _ground)


def _section_values(node: str, tmp_path: Path, models: list[dict], points: np.ndarray) -> dict:
    """Each model's value at ``points`` (scene-relative to the scene's origin, E0, N0, GROUND)
    as the view's section draws it under the ground at GROUND (``SceneModelCells.sectionAt``),
    with whether the cell drawn is resolved (``FLAG.resolved``), null where it draws none."""

    checks = f"""
const models={json.dumps(models)},points={json.dumps(points.tolist())},out={{}};
(async()=>{{for(const model of models){{const cells=await SceneModelCells.load(model,[{E0},{N0},{GROUND}]);
 out[model.quantity]=points.map(p=>{{const drawn=SceneModelCells.sectionAt(cells,p,0);
  return drawn&&[drawn.value,(cells.flags[drawn.cell]&SceneModelCells.FLAG.resolved)!==0];}});}}
 require('node:fs').writeFileSync({json.dumps(str(tmp_path / "values.json"))},JSON.stringify(out));}})()
 .catch(error=>{{console.error(error);process.exitCode=1;}});
"""
    run_node(
        node,
        tmp_path,
        cell_scripts("scene_inspection.js", "scene_model_cells.js") + checks,
        timeout=60,
    )
    return json.loads((tmp_path / "values.json").read_text(encoding="utf8"))


def _own_cells(model: Path, points: np.ndarray) -> tuple[np.ndarray, dict]:
    """The model cell holding each of ``points`` (scene-relative; -1 for none, or above the
    ground at GROUND), and the model's cell fields."""

    import pyvista as pv

    low, high = _octree_boxes()
    absolute = points + [E0, N0, GROUND]
    holds = ((absolute[:, None] >= low[None]) & (absolute[:, None] < high[None])).all(axis=2)
    own = np.where(holds.any(axis=1) & (points[:, 2] <= 0.0), holds.argmax(axis=1), -1)
    mesh = pv.read(model)
    return own, {name: np.asarray(mesh.cell_data[name]) for name in mesh.cell_data}


def _line_points(line) -> tuple:
    """The line's section (``line_section``), its pixels' rows and columns, those away from the
    row the ground crosses, and those pixels' places, scene-relative."""

    s = line_section(line)
    rows, columns = np.meshgrid(np.arange(len(s.z)), np.arange(len(s.x)), indexing="ij")
    step = float(abs(s.z[1] - s.z[0]))
    compared = np.abs(s.z[rows] - GROUND) > step / 2
    points = np.c_[
        s.x[columns[compared]],
        np.full(int(compared.sum()), LINE_N - N0),
        s.z[rows[compared]] - GROUND,
    ]
    return s, rows, compared, points


def test_a_section_draws_each_cell_of_the_joint_model_as_it_is(tmp_path):
    """Cut along an IP line, the view's section of a joint 3-D model takes at every point the
    value of the model cell holding it (``SceneModelCells.sectionAt``), below the depth of
    investigation as above it, up to the ground and not above it, nothing drawn between the
    cells' centres: the cell under each pixel of the IP package's own section of the model
    (``volume_section``'s ``cell_fields``)."""

    node = require_node("the view's sections of a 3-D model")
    line = read_runs([_ip_run(tmp_path, "L1", northing=LINE_N)], EPSG)[0]
    volume = read_volumes(_volume_run(tmp_path))[0]
    _joint_model(volume.model)
    s, rows, compared, points = _line_points(line)
    package = volume_section(line, s, volume)
    models = _models(volume.model)
    assert {model["quantity"] for model in models} == {"chargeability", "resistivity"}
    drawn = _section_values(node, tmp_path, models, points)
    own, fields = _own_cells(volume.model, points)
    for name, field in (
        ("chargeability", "chargeability_mv_v"),
        ("resistivity", "resistivity_ohm_m"),
    ):
        view = np.array([np.nan if value is None else value[0] for value in drawn[name]])
        expected = np.where(own >= 0, fields[field][own], np.nan)
        # The view draws where a cell holds the point under the ground, and nowhere else.
        assert np.array_equal(np.isfinite(view), np.isfinite(expected)), name
        held = np.isfinite(view)
        assert (
            held.sum() > 5000 and (held & (points[:, 2] < DOI_FACE_M - GROUND - 1.0)).sum() > 1000
        )
        # The view carries the values as 32-bit floats, the model holds them as 64-bit.
        assert view[held] == pytest.approx(expected[held], rel=2e-6), name
        # Each value drawn is a cell's own, the cell the package's section holds there: no more
        # values are drawn than cells.
        assert len(np.unique(view[held])) <= len(np.unique(own[held]))
        cells = package.cell_fields[name][compared]
        both = held & np.isfinite(cells)
        assert both.sum() > 5000
        assert view[both] == pytest.approx(cells[both], rel=2e-6), name


def test_a_section_s_depth_of_investigation_is_the_step_of_the_resolved_cells(tmp_path):
    """The view draws its line of the depth of investigation where the cells its run's index
    judges resolved (``FLAG_RESOLVED``: the index at most the level the run judged it at) meet
    the rest, along the cells' faces, and the cells beyond it faint: through a model whose depth
    of investigation steps 50 m deeper for 200 m and is unresolved at the ground for 50 m, each
    cell the section draws is resolved exactly where the model's index says so, so the line
    steps with the cells, with no median along the line's stations."""

    node = require_node("the view's sections of a 3-D model")
    volume = read_volumes(_volume_run(tmp_path))[0]
    _joint_model(volume.model, stepped=True)
    # Read every metre down, half a metre either side of each whole metre above the mesh's
    # base at 700.7 m, so the cells' faces lie midway between two readings.
    east, rl = np.meshgrid(np.arange(5.0, 700.0, 10.0), np.arange(-298.8, 0.0, 1.0))
    points = np.c_[east.ravel(), np.full(east.size, LINE_N - N0), rl.ravel()]
    model = next(m for m in _models(volume.model) if m["quantity"] == "chargeability")
    drawn = _section_values(node, tmp_path, [model], points)["chargeability"]
    own, fields = _own_cells(volume.model, points)
    shown = np.array([value is not None for value in drawn])
    assert np.array_equal(shown, own >= 0)
    resolved = np.array([bool(value and value[1]) for value in drawn])
    assert np.array_equal(resolved[shown], fields["sensitivity_doi_ip_index"][own[shown]] <= 0.4)
    # Down each column the cells turn from resolved to beyond at the face of the deepest
    # resolved cell: 850.7 m, 800.7 m where the model's depth of investigation steps deeper, and
    # where its cells at the ground are unresolved the line runs over them too.
    steps = {}
    for x in np.unique(points[:, 0]):
        column = (points[:, 0] == x) & shown
        z, flags = points[column, 2], resolved[column]
        order = np.argsort(-z)
        z, flags = z[order], flags[order]
        changed = np.flatnonzero(flags[1:] != flags[:-1])
        steps[x] = [round(float((z[k] + z[k + 1]) / 2 + GROUND), 1) for k in changed]
    face = DOI_FACE_M
    assert steps[105.0] == [face] and steps[405.0] == [face - 50.0]
    assert steps[625.0] == [950.7, face]
    assert {tuple(found) for found in steps.values()} == {(face,), (face - 50.0,), (950.7, face)}


def _plane_cuts(node: str, tmp_path: Path, cuts: list[tuple]) -> list[dict | None]:
    """The polygon the section's plane cuts from a model's box (``SceneSection.planeShape``) for
    each of ``cuts`` (the box's lowest and highest corners, the plane's normal and a point on
    it): its corners in their order round it and its area, summed over its fan of triangles;
    None where the plane cuts none."""

    checks = f"""
const cuts={json.dumps(cuts)};
console.log(JSON.stringify(cuts.map(([lo,hi,normal,point])=>{{const made=SceneSection.planeShape(lo,hi,normal,point);
 if(!made)return null;const p=made.positions,corner=k=>[p[3*k],p[3*k+1],p[3*k+2]];let area=0;
 for(let t=0;t<made.index.length;t+=3){{const [a,b,c]=[0,1,2].map(k=>corner(made.index[t+k]));
  const u=[0,1,2].map(k=>b[k]-a[k]),v=[0,1,2].map(k=>c[k]-a[k]);
  area+=Math.hypot(u[1]*v[2]-u[2]*v[1],u[2]*v[0]-u[0]*v[2],u[0]*v[1]-u[1]*v[0])/2;}}
 return {{corners:[...Array(p.length/3).keys()].map(corner),area}};}})));
"""
    scripts = cell_scripts("scene_model_cells.js", "scene_section.js")
    return json.loads(run_node(node, tmp_path, scripts + checks).stdout)


def test_a_section_s_plane_cuts_the_models_box_in_its_whole_polygon(tmp_path):
    """The section's plane is drawn over the whole polygon it cuts from the model's box, each
    corner once: across an axis, along the diagonal through four of the box's corners, through
    three corners, on the box's top or bottom face, and as a hexagon, with the plane's normal
    either way, the box moved and twice the size. A plane touching the box only at a corner or
    along an edge, or missing it, draws nothing. A plane within GRAZE_M (a micrometre) of a
    corner goes through it; one a millimetre either side cuts what it geometrically cuts."""

    node = require_node("the view's sections of a 3-D model")
    root2, root3 = 2**0.5, 3**0.5
    # (normal, point on the plane, area cut from the unit cube, its corners; None for no cut)
    planes = [
        ((1, 0, 0), (0.5, 0, 0), 1.0, 4),
        ((1, -1, 0), (0, 0, 0), root2, 4),
        ((1, 1, 1), (1, 0, 0), root3 / 2, 3),
        ((1, 1, 1), (1, 1, 0), root3 / 2, 3),
        ((1, 1, 1), (0.5, 0.5, 0.5), 3 * root3 / 4, 6),
        ((0, 0, 1), (0, 0, 1), 1.0, 4),
        ((0, 0, 1), (0, 0, 0), 1.0, 4),
        ((0, 0, 1), (0, 0, 1 + 1e-7), 1.0, 4),
        ((0, 0, 1), (0, 0, -1e-7), 1.0, 4),
        ((0, 0, 1), (0, 0, 0.999), 1.0, 4),
        ((0, 0, 1), (0, 0, 1.001), None, 0),
        ((0, 0, 1), (0, 0, -0.001), None, 0),
        ((1, -1, 0), (1e-7, 0, 0), root2, 4),
        ((1, -1, 0), (-1e-7, 0, 0), root2, 4),
        ((1, -1, 0), (1e-3, 0, 0), root2 * (1 - 1e-3), 4),
        ((1, -1, 0), (-1e-3, 0, 0), root2 * (1 - 1e-3), 4),
        ((1, 1, 1), (0, 0, 0), None, 0),
        ((1, 1, 1), (1, 1, 1), None, 0),
        ((1, 1, 0), (0, 0, 0), None, 0),
        ((1, 1, 0), (1, 1, 0), None, 0),
        ((1, 0, 0), (2, 0, 0), None, 0),
    ]
    cuts, wanted = [], []
    for lo, size in (((0.0, 0.0, 0.0), 1.0), ((100.5, -20.25, 7.0), 2.0)):
        hi = [corner + size for corner in lo]
        for normal, point, area, corners in planes:
            for sign in (1, -1):
                moved = [lo[k] + size * point[k] for k in range(3)]
                cuts.append((list(lo), hi, [sign * value for value in normal], moved))
                wanted.append(None if area is None else (area * size**2, corners))
    drawn = _plane_cuts(node, tmp_path, cuts)
    for cut, want, made in zip(cuts, wanted, drawn, strict=True):
        if want is None:
            assert made is None, (cut, made)
            continue
        assert made is not None, cut
        corners = np.round(np.asarray(made["corners"]), 6)
        assert len({tuple(corner) for corner in corners}) == len(corners) == want[1], (cut, made)
        assert made["area"] == pytest.approx(want[0], rel=1e-9), (cut, made)


CHARGEABILITY = "ip-3d: IP_3D|chargeability"
#: The joint model's depth of investigation: its cells centred above 850 m are resolved.
DOI_FACE_M = 850.7


def _view(model: Path) -> tuple[dict, list[dict]]:
    """A licence view over the joint model, with its chargeability shells at the run's threshold
    (5 mV/V) and its 90th percentile (7 mV/V), hidden, and the model's cells."""

    from mining_pipeline.products import color_ramps
    from mining_pipeline.products.scene_compose import cell_mask
    from tests.helpers.scenes import _scene

    models = _models(model)
    scene = _scene()
    # The view's ground rises 4 m every 100 m east, 1000 m 300 m east of E0, on 50 m cells.
    east = np.linspace(E0 - 100, E0 + 700, 17)
    rise = np.tile(GROUND + 0.04 * (east - E0 - 300.0), 5)
    scene["terrain"] = {
        "nx": 17, "ny": 5, "extent": [E0 - 100, N0 - 100, E0 + 700, N0 + 100],
        "z": base64.b64encode(rise.astype("<f4").tobytes()).decode(),
        "observed_valid": [True] * rise.size, "derived_interpolated": [False] * rise.size,
        "min": float(rise.min()), "max": float(rise.max()),
    }  # fmt: skip
    scene |= {
        "origin": [E0, N0, GROUND],
        "bounds": {"emin": E0 - 100, "emax": E0 + 702, "nmin": N0 - 100, "nmax": N0 + 102,
                   "zmin": 700.0, "zmax": GROUND},
        "view_span_m": 900,
        "surface_elevation_m": GROUND,
        "drillholes": [],
        "geology": [],
        "models": models,
        "shell_scales": {name: color_ramps.shell_scale_legend(name) for name in color_ramps.SHELL_SCALES},
    }  # fmt: skip
    common = {"quantity": "chargeability", "unit": "mV/V", "category": "ip",
              "scope": "ip-3d: IP_3D", "scope_area": "North", "scope_method": "3-D IP",
              "scale": "chargeability", "visible_default": False, "colour": [0.97, 0.88, 0.15],
              "cell_mask": cell_mask(np.ones((8, 4, 12), bool), (E0 + 200, N0 - 20, 880.0), 10.0)}  # fmt: skip
    scene["bodies"] = [
        {**common, "name": "Chargeability 5", "level": 5.0, "level_kind": "absolute"},
        {**common, "name": "Chargeability P90", "level": 7.0, "level_kind": "percentile", "percentile": 90.0},
    ]  # fmt: skip
    return scene, models


CHECKS = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try{
  groundOpacity=0;showGround=showFloor=false;
  const context=canvas.getContext('webgl2'),W=canvas.width,H=canvas.height,rect=canvas.getBoundingClientRect();
  const key='ip-3d: IP_3D|chargeability',model=S.models.find(m=>m.key===key),doi=850.7-O[2];
  const settle=async ready=>{for(let k=0;k<400&&!ready();k++){draw();await new Promise(r=>setTimeout(r,25));}draw();};
  const cells=await SceneModelCells.load(model,O);
  const frame=()=>{draw();const data=new Uint8Array(W*H*4);context.readPixels(0,0,W,H,context.RGBA,context.UNSIGNED_BYTE,data);return data;};
  // Every 9th pixel the section is drawn at: its colour against the colour of what the twin
  // draws at the point under the pixel's centre (SceneModelCells.sectionAt) on the colouring the
  // page draws it on, a step either side, and where on that colouring the value lies; a cell
  // beyond the depth of investigation, drawn faint, apart.
  const compare=skip=>{const colouring=SceneModelCells.colouring(model,SHELL_SCALES,sectionStretch),band=colouring.band,data=frame();let n=0,matched=0,worst=0;const points=[],places=[],beyond={n:0,unlike:0,z:Infinity,points:[]};
   for(let y=4;y<H-4;y+=9)for(let x=4;x<W-4;x+=9){const hit=threePick(rect.left+x+.5,rect.top+y+.5);if(hit?.key!=='section'||skip(hit.point))continue;
    const drawn=SceneModelCells.sectionAt(cells,hit.point,sections.groundOf(hit.point));if(drawn===null)continue;
    const place=SceneModelCells.position(colouring,drawn.value),i=4*((H-1-y)*W+x),at=Math.round(place*256);
    const gap=Math.min(...[at-1,at,at+1].filter(k=>k>=0&&k<=256).map(k=>Math.max(...[0,1,2].map(c=>Math.abs(band[3*k+c]-data[i+c])))));
    if(!(cells.flags[drawn.cell]&SceneModelCells.FLAG.resolved)){beyond.n++;if(gap>20)beyond.unlike++;beyond.z=Math.min(beyond.z,hit.point[2]);beyond.points.push(hit.point);continue;}
    n++;if(gap<=2)matched++;worst=Math.max(worst,gap);points.push(hit.point);places.push(place);}
   return {n,matched,worst,points,places,beyond};};
  const summary=c=>({n:c.n,matched:c.matched,worst:c.worst,z:c.points.length?[Math.min(...c.points.map(p=>p[2])),Math.max(...c.points.map(p=>p[2]))]:null,
   spread:c.places.length?[Math.min(...c.places),Math.max(...c.places)]:null,beyond:{n:c.beyond.n,unlike:c.beyond.unlike,z:c.beyond.z}});
  const entry=()=>document.querySelector(`#legend-layers [data-model="${CSS.escape(key)}"]`);
  const legendOf=()=>{updateLegend();const e=entry(),swatch=document.getElementById('section-stretch');
   return {text:e?.textContent??null,ramp:e?.querySelector('.ramp')?.style.background??null,scaleBar:!!e?.querySelector('.scale-bar[data-scale="chargeability"]'),switchOn:swatch?swatch.checked:null,switchText:swatch?.closest('.entry')?.textContent??null};};
  // A vertical section along the line, faced square on.
  slicing=true;sliceMode='vertical';sliceAz=90;sliceDip=90;sliceCentre=[300,7.3,-150];sliceOffset=0;sliceWidth=10;sliceModel=key;updateClip();renderSlice();
  camera.orient(0,1.5707);camera.frame([300,7.3,-150*vexag],420);
  await settle(()=>sections?.drawn()===key);
  const vertical=compare(p=>Math.abs(p[2]-doi)<4);result.vertical=summary(vertical);
  result.offPlane=Math.max(...vertical.points.map(p=>Math.abs(p[1]-7.3)));
  // Up to the ground the view draws and not above it, and not above the model's own cells,
  // whose top is 0.7 m above the origin, where the ground stands higher: no cell is carried up.
  result.carried=vertical.points.filter(p=>p[2]>0.75).length;
  {const drawnFrame=frame();sliceModel='';renderSlice();await settle(()=>!sections?.drawn());const blank=frame();sliceModel=key;renderSlice();await settle(()=>sections?.drawn()===key);
   const differs=(x,z)=>{const p=project(x+O[0],7.3+O[1],z+O[2]);const i=4*((H-1-Math.round(p.y))*W+Math.round(p.x));return Math.abs(drawnFrame[i]-blank[i])+Math.abs(drawnFrame[i+1]-blank[i+1])+Math.abs(drawnFrame[i+2]-blank[i+2])>12;};
   result.toGround=[100,200].map(x=>{const g=sections.groundOf([x,7.3,0]);return [g,differs(x,g-3),differs(x,g+3)];});
   result.toTop=[440,500].map(x=>[sections.groundOf([x,7.3,0]),differs(x,-2.3),differs(x,2.5)]);
   result.beyondDrawn=[100,300,500].map(x=>differs(x,doi-30));}
  result.legend=legendOf();
  // The depth of investigation, a black line where the section crosses it.
  {const data=frame();let found=0,tried=0;const missed=[];for(let x=20;x<=680;x+=20){const p=project(x+O[0],7.3+O[1],doi+O[2]);
    if(!p||p.x<0||p.x>=W||p.y<4||p.y>=H-4)continue;tried++;
    const px=Math.round(p.x),py=Math.round(p.y);let black=false;for(let d=-3;d<=3;d++){const i=4*((H-1-(py+d))*W+px);if(data[i]<12&&data[i+1]<12&&data[i+2]<12)black=true;}if(black)found++;else missed.push([x,px,py]);}
   result.doiLine=[found,tried,missed];}
  // What the pointer reads on the section: the model's value and the depth below the ground.
  {const p=vertical.points.find(q=>q[2]>doi+5&&q[2]<-20);cursor=p;cursorLayer='section';updateStatus();
   result.pointer={text:document.getElementById('coords').textContent,value:sections.valueAt(p),depth:GZ(p[0]+O[0],p[1]+O[1])-(p[2]+O[2])};
   const q=vertical.beyond.points.find(r=>r[2]<doi-20);cursor=q;updateStatus();result.pointerBelow=document.getElementById('coords').textContent;}
  // The switch in the legend returns the section to the shells' fixed scale, and back.
  document.getElementById('section-stretch').click();await settle(()=>true);
  result.shells=summary(compare(p=>Math.abs(p[2]-doi)<4));result.shellsLegend=legendOf();
  document.getElementById('section-stretch').click();await settle(()=>true);
  result.restretched=summary(compare(p=>Math.abs(p[2]-doi)<4));
  // Dipping 60 degrees south, faced square on.
  sliceDip=60;updateClip();renderSlice();document.getElementById('slice-face').click();camera.frame([300,7.3,-150*vexag],420);
  await settle(()=>true);
  const dipping=compare(p=>Math.abs(p[2]-doi)<5);result.dipping=summary(dipping);
  result.dipText=document.getElementById('slice-dip').nextElementSibling.textContent;
  result.dipOff=Math.max(...dipping.points.map(p=>Math.abs((p[0]-clip.c[0])*clip.n[0]+(p[1]-clip.c[1])*clip.n[1]+(p[2]-clip.cz)*clip.nz)));
  // A horizontal cut at 920 m, and the model 60 m below the ground, seen from above.
  sliceMode='horizontal';sliceZ=920;updateClip();renderSlice();camera.orient(0,0.3);camera.frame([300,0,-80*vexag],420);
  await settle(()=>true);result.horizontal=summary(compare(()=>false));
  sliceMode='depth';sliceDepth=60;updateClip();renderSlice();await settle(()=>true);
  const depth=compare(()=>false);result.depth=summary(depth);result.depthOff=Math.max(...depth.points.map(p=>Math.abs(p[2]-(0.04*(p[0]-300)-60))));
  result.depthControl=!document.getElementById('slice-depth').closest('div').hidden;
  // The model's cells at or above the shells' levels and at the top of the slider, on the
  // model's own stretch, then on the shells' scale by the legend's switch, and back.
  slicing=false;sliceMode='off';updateClip();renderSlice();camera.orient(0.6,1.0);camera.frame([300,0,-150*vexag],700);
  const blank=frame(),changed=(data,from=blank)=>{let n=0;for(let i=0;i<data.length;i+=4)if(Math.abs(data[i]-from[i])+Math.abs(data[i+1]-from[i+1])+Math.abs(data[i+2]-from[i+2])>12)n++;return n;};
  volumeOpen=true;volumeModel=key;volumeCutoff=null;renderVolume();
  await settle(()=>volumes?.drawn()===key&&!!document.getElementById('volume-cutoff'));
  const panel=()=>document.getElementById('volume-panel');
  result.volume={presets:[...panel().querySelectorAll('#volume-presets button')].map(b=>[b.textContent,b.dataset.tip,b.getAttribute('aria-pressed')]),
   low:volumes.summary(),lowText:panel().textContent,lowPixels:changed(frame()),legend:legendOf()};
  {const stretched=frame();document.getElementById('section-stretch').click();await settle(()=>true);const shells=frame();
   result.volume.recoloured=changed(shells,stretched);result.volume.shellsLegend=legendOf();result.volume.shellsCutoff=volumes.summary().cutoff;
   result.volume.beyondRow=[...panel().querySelectorAll('dt,th,td,dd,div,span')].some(e=>e.textContent.trim()==='Beyond the depth of investigation (faint)');
   document.getElementById('section-stretch').click();await settle(()=>true);result.volume.restretched=changed(frame(),stretched);}
  panel().querySelector('#volume-presets button[data-level="1"]').click();
  result.volume.high=volumes.summary();result.volume.highPixels=changed(frame());result.volume.basis=panel().querySelector('#volume-basis').textContent;
  const slider=panel().querySelector("#volume-cutoff");slider.value=slider.min;slider.dispatchEvent(new Event("input"));result.volume.bottom=volumes.summary();
  slider.value=String(+slider.max-1);slider.dispatchEvent(new Event('input'));
  result.volume.top=volumes.summary();result.volume.topText=slider.nextElementSibling.textContent;
  volumeOpen=false;renderVolume();result.volume.closedPixels=changed(frame());result.volume.closedLegend=legendOf();volumeOpen=true;renderVolume();
  // Models of one title, two fits of one joint model and two runs' fits of one name.
  {const twin=(scope)=>({...model,key:`${scope}|chargeability`,scope}),list=document.createElement('select');
   const scopes=['ip-3d: IP_3D_2','ip-3d-r2: IP_3D'],shells=[...S.bodies,...scopes.flatMap(scope=>S.bodies.map(b=>({...b,scope})))];
   list.innerHTML=SceneSection.options([model,...scopes.map(twin)],shells,key,'None');result.options=[...list.options].map(o=>o.textContent);}
  // In Mongolian.
  SceneI18n.set('mn');slicing=true;sliceMode='vertical';updateClip();renderSlice();renderVolume();await settle(()=>true);
  result.mn={slice:document.getElementById('slice-panel').textContent,volume:panel().textContent,dip:document.getElementById('slice-dip').nextElementSibling.textContent,legend:legendOf()};
  SceneI18n.set('en');
  result.glError=context.getError();
 }catch(e){result.error=String(e&&e.stack||e);}
 finally{const out=document.createElement('pre');out.id='model-sections-result';out.textContent=JSON.stringify(result);document.body.append(out);}
},300));
"""


def test_the_view_draws_a_model_s_sections_and_its_cells_at_a_cutoff(tmp_path):
    """On the slice's plane, vertical, dipping or horizontal, or a depth below the ground, the
    section is drawn in the colour of the value of the cell under each pixel, on the model's own
    stretch: the cells beyond the depth of investigation too, faint, its black line where the
    resolved cells meet them, up to the ground the view draws and not above it nor above the
    model's own cells; the pointer reads the value and its depth. At a cutoff the volume holds
    the model's cells at or above it inside the depth of investigation, solid, and those beyond
    it, faint, each counted and measured as the cells are, its presets the shells' levels. The
    legend draws the stretch's bar, and its switch returns both to the shells' scale."""

    from mining_pipeline.products.scene_browser import render_scene_html
    from mining_pipeline.products.scene_model_cells import (
        FLAG_BEYOND,
        FLAG_INSIDE,
        FLAG_VALUE,
        read_model_cells,
    )
    from tests.helpers.browser import before_first_draw, browser_result, require_browser

    browser = require_browser("the view's sections and volumes of a 3-D model")
    volume = read_volumes(_volume_run(tmp_path))[0]
    _joint_model(volume.model)
    scene, models = _view(volume.model)
    page = before_first_draw(render_scene_html(scene), CHECKS)
    result = browser_result(
        browser, tmp_path, page, "model-sections-result", budget_ms=20000, timeout=240
    )
    assert "error" not in result, result["error"]
    assert result["glError"] == 0
    doi = DOI_FACE_M - GROUND
    for name in ("vertical", "shells", "restretched", "dipping", "horizontal", "depth"):
        drawn = result[name]
        assert drawn["n"] > 200, (name, drawn)
        assert drawn["matched"] >= 0.99 * drawn["n"], (name, drawn)
    # On the model's own stretch a chargeability of 2 to 10 mV/V spans its palette, end to end;
    # on the shells' scale of 1 to 100 mV/V it is a third of it.
    for name in ("vertical", "restretched"):
        low, high = result[name]["spread"]
        assert low < 0.05 and high > 0.95, (name, result[name])
    low, high = result["shells"]["spread"]
    assert low > 0.1 and high < 0.55 and high - low < 0.4, result["shells"]
    # The section goes on below the depth of investigation, as the package's does, down the
    # model's mesh, its cells there faint, unlike their colours drawn solid; it reaches the ground
    # where the model's cells do, and stops at their top where the ground stands above them.
    beyond = result["vertical"]["beyond"]
    assert beyond["n"] > 200 and beyond["unlike"] >= 0.95 * beyond["n"], beyond
    assert beyond["z"] < doi - 100.0 and all(result["beyondDrawn"]), result
    assert result["vertical"]["z"][0] > doi - 1.0
    assert result["carried"] == 0
    for ground, under, over in result["toGround"]:
        assert ground + 3.0 < 0.75 and under and not over, result["toGround"]
    for ground, under, over in result["toTop"]:
        assert ground > 2.5 and under and not over, result["toTop"]
    assert result["offPlane"] < 0.01 and result["dipOff"] < 0.05
    assert result["doiLine"][0] == result["doiLine"][1] > 20, result["doiLine"]
    assert result["dipText"] == "60° towards 180°"
    assert result["horizontal"]["z"] == pytest.approx([920.0 - GROUND] * 2, abs=0.01)
    # The depth slice follows the ground the view draws, 60 m under it.
    assert result["depthOff"] < 0.01
    assert result["depth"]["z"][1] - result["depth"]["z"][0] > 10.0
    assert result["depthControl"] is True
    pointer = result["pointer"]
    value = float(f"{pointer['value']:.3g}")
    assert f"Chargeability · North · 3-D IP: {value:,g} mV/V" in pointer["text"]
    assert f"{round(pointer['depth'])} m below ground" in pointer["text"]
    assert "below the depth of investigation" not in pointer["text"]
    assert "below the depth of investigation" in result["pointerBelow"]
    # The legend: the model's stretch, its bar in the palette's colours, and the switch on;
    # switched off, the shells' scale's bar.
    stretch = next(m for m in models if m["key"] == CHARGEABILITY)["stretch"]
    for legend in (result["legend"], result["volume"]["legend"]):
        assert legend["switchOn"] is True and not legend["scaleBar"]
        assert (
            f"{stretch['minimum']:,.3f} to {stretch['maximum']:,.3f} mV/V · linear · plasma"
            in legend["text"]
        )
        assert legend["ramp"].count("rgb(") == len(stretch["colours"]) == 9
        assert "own 2nd-98th percentile stretch" in legend["text"]
        assert "Each section, and each 3-D model's volume, on its own" in legend["switchText"]
    for legend in (result["shellsLegend"], result["volume"]["shellsLegend"]):
        assert legend["switchOn"] is False and legend["scaleBar"]
    assert result["volume"]["closedLegend"]["text"] is None
    # The volume: the cells inside the depth of investigation at or above each cutoff, by a
    # count of the model's own cells, recoloured, not changed, by the switch.
    cells = read_model_cells(next(m for m in models if m["key"] == CHARGEABILITY)["cells"])
    inside = (cells.flags & FLAG_INSIDE > 0) & (cells.flags & FLAG_VALUE > 0)
    outside = (cells.flags & FLAG_BEYOND > 0) & (cells.flags & FLAG_VALUE > 0)
    drawn = result["volume"]
    for at in ("low", "high", "top", "bottom"):
        held = inside & (cells.values >= drawn[at]["cutoff"])
        assert drawn[at]["cells"] == int(held.sum()), at
        assert drawn[at]["cubic"] == pytest.approx(float((cells.side[held] ** 3).sum())), at
        faint = outside & (cells.values >= drawn[at]["cutoff"])
        assert drawn[at]["beyondCells"] == int(faint.sum()), at
        assert drawn[at]["beyondCubic"] == pytest.approx(float((cells.side[faint] ** 3).sum())), at
        assert drawn[at]["least"] == pytest.approx(float(cells.values[held].min()), rel=1e-6)
        assert drawn[at]["greatest"] == pytest.approx(float(cells.values[held].max()), rel=1e-6)
    assert drawn["low"]["cutoff"] == 5.0 and drawn["high"]["cutoff"] == 7.0
    assert drawn["shellsCutoff"] == 5.0
    assert drawn["low"]["cells"] > drawn["high"]["cells"] > drawn["top"]["cells"] > 0
    assert drawn["bottom"]["beyondCells"] > 0 and drawn["beyondRow"] is True
    assert drawn["lowPixels"] > drawn["highPixels"] > 0 and drawn["closedPixels"] == 0
    assert drawn["recoloured"] > 0.5 * drawn["lowPixels"] and drawn["restretched"] == 0
    assert [name for name, _, _ in drawn["presets"]] == [
        "Chargeability ≥ 5 mV/V (chargeable threshold)",
        "Chargeability ≥ 7 mV/V (P90)",
    ]
    assert [pressed for _, _, pressed in drawn["presets"]] == ["true", "false"]
    assert drawn["presets"][0][1] == "the chargeable threshold the run recorded for the fit"
    assert "90th percentile" in drawn["presets"][1][1]
    assert drawn["basis"].startswith("Chargeability ≥ 7 mV/V (P90): the 90th percentile")
    assert f"{drawn['low']['cells']:,}" in drawn["lowText"]
    assert "not a tonnage, a grade or a resource" in drawn["lowText"]
    assert drawn["topText"].endswith("mV/V")
    assert result["options"] == [
        "None",
        "Chargeability · North · 3-D IP (ip-3d: IP_3D)",
        "Chargeability · North · 3-D IP (IP_3D_2)",
        "Chargeability · North · 3-D IP (ip-3d-r2: IP_3D)",
    ]
    mongolian = result["mn"]
    assert "Загвар" in mongolian["slice"]
    assert "Судалгааны гүнээс цаашх нүднүүд бүдэг" in mongolian["slice"]
    assert "огтлол түүнээс доош үргэлжилнэ" in mongolian["slice"]
    assert "Хязгаарын утга" in mongolian["volume"] and "тонн" in mongolian["volume"]
    assert "Beyond the depth of investigation" not in mongolian["volume"], mongolian["volume"]
    assert mongolian["dip"] == "180° чиглэлд 60°"
    assert "Загварын өөрийн 2–98-р перцентилийн сунгалт" in mongolian["legend"]["text"]
    assert "Зүсэлт бүрийг өөрийн сунгалтаар" in mongolian["legend"]["switchText"]
    assert "Зүсэлт бүр болон 3D загвар бүрийн эзлэхүүн" in mongolian["legend"]["switchText"]
