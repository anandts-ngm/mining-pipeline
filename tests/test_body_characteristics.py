"""A body's characteristics read from its cells: synthetic bodies whose answers are known."""

import math

import numpy as np
import pytest

from mining_pipeline.core.interpretation import body_characteristics as bc
from tests.helpers.scenes import record_doi_levels

CELL = 5.0


def _lattice(half: float) -> np.ndarray:
    axis = np.arange(-half, half + CELL / 2, CELL)
    x, y, z = np.meshgrid(axis, axis, axis, indexing="ij")
    return np.column_stack((x.ravel(), y.ravel(), z.ravel()))


def _slab(strike: float, dip: float, along: float, down: float, thick: float) -> np.ndarray:
    """The cells of a slab ``along`` m long on strike, ``down`` m down dip and ``thick`` m
    thick, dipping ``dip`` degrees to the right of ``strike``, centred far from the origin."""

    towards, steep = math.radians(strike + 90.0), math.radians(dip)
    normal = np.array(
        (math.sin(steep) * math.sin(towards), math.sin(steep) * math.cos(towards), math.cos(steep))
    )
    strike_unit = np.array((math.sin(math.radians(strike)), math.cos(math.radians(strike)), 0.0))
    down_unit = np.cross(normal, strike_unit)
    if down_unit[2] > 0:
        down_unit = -down_unit
    points = _lattice(max(along, down) / 2 + thick)
    inside = (
        (np.abs(points @ normal) <= thick / 2)
        & (np.abs(points @ strike_unit) <= along / 2)
        & (np.abs(points @ down_unit) <= down / 2)
    )
    return points[inside] + np.array((500_000.0, 5_000_000.0, 1_200.0))


def test_a_slab_gives_its_strike_dip_dip_direction_extents_and_true_thickness():
    found = bc.of_cells(_slab(45.0, 60.0, 400.0, 300.0, 30.0), CELL, open_fraction=0.0)
    assert found["shape"] == "tabular" and found["plane"] == "defined"
    assert found["shortest_to_middle"] <= 1 / 3
    assert found["strike_deg"] == pytest.approx(45.0, abs=1.0)
    assert found["dip_deg"] == pytest.approx(60.0, abs=1.0)
    assert found["dip_direction_deg"] == pytest.approx(135.0, abs=1.0)
    assert found["dip_class"] == "steeply inclined"
    # Each extent is the cells' spread along the direction widened by a cell's projection on it.
    assert found["strike_length_m"] == pytest.approx(400.0 + CELL * math.sqrt(2), rel=0.03)
    assert found["down_dip_extent_m"] == pytest.approx(300.0, rel=0.05)
    assert found["true_thickness_m"] == pytest.approx(30.0, rel=0.1)
    assert found["pieces"] == 1
    # Square enough in its plane (400 by 300 m) to have no long axis to plunge.
    assert found["plunge_deg"] is None and found["trend_deg"] is None


def _lens(strike: float, dip: float, semi_axes: tuple[float, float, float]) -> np.ndarray:
    """The cells of an ellipsoid with ``semi_axes`` along its strike, down its dip and across
    it, dipping ``dip`` degrees to the right of ``strike``."""

    towards, steep = math.radians(strike + 90.0), math.radians(dip)
    normal = np.array(
        (math.sin(steep) * math.sin(towards), math.sin(steep) * math.cos(towards), math.cos(steep))
    )
    strike_unit = np.array((math.sin(math.radians(strike)), math.cos(math.radians(strike)), 0.0))
    down_unit = np.cross(normal, strike_unit)
    points = _lattice(max(semi_axes) + CELL)
    along, down, across = semi_axes
    inside = (
        (points @ strike_unit / along) ** 2
        + (points @ down_unit / down) ** 2
        + (points @ normal / across) ** 2
    ) <= 1.0
    return points[inside]


def test_a_flattened_lens_gives_its_plane_as_weakly_defined():
    """A lens whose shortest span is half its intermediate (Zingg's flattened, short of the
    inventory's sheet) still has its shortest axis as a pole: its strike, dip and dip direction
    are given, marked weakly defined, with its true thickness, the mean through an ellipsoid
    along that axis (four thirds of its semi-axis there)."""

    found = bc.of_cells(_lens(45.0, 60.0, (130.0, 100.0, 50.0)), CELL, open_fraction=0.0)
    assert found["shape"] == "lenticular" and found["plane"] == "weakly defined"
    # Each span is widened by a cell, the shortest the most in proportion.
    assert found["shortest_to_middle"] == pytest.approx(0.5, abs=0.05)
    assert found["strike_deg"] == pytest.approx(45.0, abs=2.0)
    assert found["dip_deg"] == pytest.approx(60.0, abs=2.0)
    assert found["dip_direction_deg"] == pytest.approx(135.0, abs=2.0)
    assert found["true_thickness_m"] == pytest.approx(4 / 3 * 50.0, rel=0.1)
    assert found["strike_length_m"] > found["down_dip_extent_m"] > found["true_thickness_m"]
    # Open at depth and dipping under 45 degrees, it loses it as a sheet would.
    shallow = bc.of_cells(_lens(45.0, 20.0, (130.0, 100.0, 50.0)), CELL, open_fraction=0.8)
    assert shallow["plane"] == "open at depth" and shallow["dip_deg"] is None


def _sheet(turn: float, *, layers: int = 0, thick: float = 0.0) -> np.ndarray:
    """A sheet 300 m long, its long side ``turn`` degrees east of north: horizontal and
    ``layers`` cells thick, or vertical, ``thick`` m across and 200 m tall. Its cells are
    symmetric about its own plane, so its normal is exactly vertical or exactly level and only
    rounding gives it a horizontal or a vertical part."""

    points = _lattice(220.0)
    along = np.array((math.sin(math.radians(turn)), math.cos(math.radians(turn)), 0.0))
    across = np.array((along[1], -along[0], 0.0))
    if layers:
        inside = (np.abs(points @ along) <= 150.0) & (np.abs(points @ across) <= 50.0)
        inside &= (points[:, 2] >= 0.0) & (points[:, 2] < layers * CELL)
    else:
        inside = (np.abs(points @ along) <= 150.0) & (np.abs(points @ across) <= thick / 2)
        inside &= np.abs(points[:, 2]) <= 100.0
    return points[inside] + np.array((500_000.0, 5_000_000.0, 1_200.0))


SHIFTS = ((0.0, 0.0, 0.0), (2.5, 1.25, 0.0), (1_000.0, -3_000.0, 40.0), (-0.3, 0.7, -5.0))


@pytest.mark.parametrize("layers", [1, 2])
@pytest.mark.parametrize("turn", [0.0, 30.0, 117.0])
def test_a_horizontal_sheet_has_no_strike_or_dip_direction_wherever_it_lies(turn, layers):
    """GEO-02: a level plane's normal has no horizontal part, so its strike and dip direction
    were whatever bearing rounding gave it, and moved when the body was moved."""

    for shift in SHIFTS:
        found = bc.of_cells(_sheet(turn, layers=layers) + np.array(shift), CELL, open_fraction=0.0)

        assert found["plane"] == "defined"
        assert found["dip_deg"] == 0.0 and found["dip_class"] == "horizontal"
        assert found["strike_deg"] is None and found["dip_direction_deg"] is None
        assert found["strike_length_m"] is None and found["down_dip_extent_m"] is None
        assert found["true_thickness_m"] == pytest.approx(layers * CELL, rel=0.02)
        # Its plan still has a long axis: a bearing of its footprint, not a strike.
        assert found["plunge_deg"] == 0.0
        assert found["trend_deg"] == pytest.approx(turn % 180.0, abs=2.0)


@pytest.mark.parametrize("turn", [0.0, 30.0, 117.0])
def test_a_vertical_sheet_strikes_as_a_line_and_dips_to_neither_side(turn):
    for shift in SHIFTS:
        found = bc.of_cells(_sheet(turn, thick=12.0) + np.array(shift), CELL, open_fraction=0.0)

        assert found["plane"] == "defined"
        assert found["dip_deg"] == 90.0 and found["dip_direction_deg"] is None
        assert found["strike_deg"] == pytest.approx(turn % 180.0, abs=2.0)
        assert found["down_dip_extent_m"] == pytest.approx(200.0 + CELL, rel=0.03)
        assert found["strike_length_m"] == pytest.approx(300.0, rel=0.05)


def test_a_shallow_slab_open_at_depth_keeps_no_plane():
    found = bc.of_cells(_slab(45.0, 20.0, 400.0, 300.0, 30.0), CELL, open_fraction=0.8)
    assert found["shape"] == "tabular" and found["plane"] == "open at depth"
    assert found["dip_deg"] is None and found["true_thickness_m"] is None


def test_a_vertical_pipe_plunges_90_with_no_trend_strike_or_dip():
    points = _lattice(160.0)
    pipe = points[(np.hypot(points[:, 0], points[:, 1]) <= 30.0) & (np.abs(points[:, 2]) <= 150.0)]
    found = bc.of_cells(pipe, CELL)
    assert found["shape"] == "pipe-like"
    assert found["plunge_deg"] == pytest.approx(90.0)
    assert found["trend_deg"] is None
    assert found["plane"] == "not flattened"
    assert found["strike_deg"] is None and found["dip_deg"] is None
    assert found["true_thickness_m"] is None


def test_an_equant_blob_has_no_orientation():
    points = _lattice(70.0)
    blob = points[np.linalg.norm(points, axis=1) <= 60.0]
    found = bc.of_cells(blob, CELL)
    assert (found["shape"], found["equant"], found["plane"]) == ("irregular", True, "not flattened")
    for name in ("strike_deg", "dip_deg", "dip_direction_deg", "plunge_deg", "trend_deg"):
        assert found[name] is None
    assert found["centroid_m"] == pytest.approx([0.0, 0.0, 0.0], abs=0.1)
    # Open at depth, it still has no plane to lose: only a flattened body's would be the depth of
    # investigation's.
    assert bc.of_cells(blob, CELL, open_fraction=0.9)["plane"] == "not flattened"


def test_a_body_of_two_pieces_reports_two():
    points = _lattice(60.0)
    cube = points[np.all(np.abs(points) <= 10.0, axis=1)]
    found = bc.of_cells(np.vstack((cube, cube + (100.0, 0.0, 0.0))), CELL)
    assert found["pieces"] == 2
    # Cells touching at an edge only are two pieces, as the inventory separates its bodies.
    corner = np.array(((0.0, 0.0, 0.0), (CELL, CELL, 0.0)))
    assert bc.piece_count(corner, CELL) == 2
    assert bc.piece_count(np.array(((0.0, 0.0, 0.0), (CELL, 0.0, 0.0))), CELL) == 1


def test_a_body_too_small_for_a_shape_gives_none():
    found = bc.of_cells(np.array(((0.0, 0.0, 0.0), (CELL, 0.0, 0.0), (2 * CELL, 0.0, 0.0))), CELL)
    assert found["shape"] is None and found["plane"] == "too few cells"
    assert found["plunge_deg"] is None and found["axes_m"][0] == pytest.approx(3 * CELL)


@pytest.mark.parametrize(
    ("spans", "shape", "equant"),
    [
        ((100.0, 90.0, 80.0), "irregular", True),
        ((200.0, 100.0, 80.0), "irregular", False),
        ((100.0, 90.0, 50.0), "lenticular", False),
        ((100.0, 90.0, 30.0), "tabular", False),
        ((330.0, 100.0, 90.0), "pipe-like", False),
    ],
)
def test_the_shape_classes_follow_zingg_and_the_inventory(spans, shape, equant):
    assert bc.shape_of(spans) == (shape, equant)


@pytest.mark.parametrize(
    ("dip", "word"),
    [
        (1.0, "horizontal"),
        (10.0, "shallow dipping"),
        (30.0, "moderately inclined"),
        (60.0, "steeply inclined"),
        (80.0, "very steep"),
        (88.0, "vertical"),
        (90.0, "vertical"),
    ],
)
def test_a_dip_is_named_by_its_class(dip, word):
    assert bc.dip_class(dip) == word


def test_a_property_is_the_median_and_p10_to_p90_of_the_cells_a_model_reads():
    values = np.array([np.nan, *np.arange(1.0, 11.0)])
    found = bc.property_summary(
        values, quantity="chargeability", unit="mV/V", model="IP_3D", run="ip-r1"
    )
    assert found == {
        "quantity": "chargeability",
        "unit": "mV/V",
        "model": "IP_3D",
        "run": "ip-r1",
        "cells": 10,
        "share": round(10 / 11, 3),
        "p10": 1.9,
        "median": 5.5,
        "p90": 9.1,
    }
    assert (
        bc.property_summary(np.full(4, np.nan), quantity="q", unit="u", model="m", run="r") is None
    )


def test_the_view_characterises_every_body_it_draws_and_reads_each_model_in_it(tmp_path):
    """Each deposit body and each piece of a shell's solid carries its characteristics, read
    where the view is made, and what every model of the view reads in its cells, named with its
    run: the magnetic block (5 by 5 by 4 cells of 0.06 SI in 0.001 SI) has no plane, being
    nearly equant, and reads 0.06 SI in its own model and 0.001 SI beside the chargeable body."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from tests.test_scene_deposits import _view

    facts, out = _view(tmp_path)
    scene = read_scene_payload(out / facts["html"])
    deposits = {
        body["deposit"]["target"]: body["deposit"]["characteristics"]
        for body in scene["bodies"]
        if "deposit" in body
    }
    magnetic, chargeable = deposits["mag G01-SCALAR-01"], deposits["ip IP3D-01"]
    assert magnetic["kind"] == chargeable["kind"] == bc.INTERPRETED_BODY
    assert (magnetic["cells"], magnetic["pieces"], magnetic["plane"]) == (100, 1, "not flattened")
    assert magnetic["shape"] == "irregular" and magnetic["equant"]
    assert magnetic["axes_m"] == pytest.approx([125.0, 125.0, 100.0], abs=0.1)
    assert magnetic["inside_doi_share"] == 1.0 and magnetic["doi_basis"]
    own = {(item["run"], item["quantity"]): item for item in magnetic["properties"]}
    assert own["mag", "susceptibility"]["median"] == pytest.approx(0.06)
    assert own["mag", "susceptibility"]["share"] == 1.0
    beside = {(item["run"], item["quantity"]): item for item in chargeable["properties"]}
    assert beside["mag", "susceptibility"]["p90"] == pytest.approx(0.001)
    assert {"chargeability", "resistivity"} <= {quantity for run, quantity in beside if run == "ip"}
    pieces = [
        found
        for body in scene["bodies"]
        if "deposit" not in body
        for found in (body.get("solid_pieces") or {}).get("characteristics") or []
        if found is not None
    ]
    # A piece of a shell is the model drawn at the shell's level, not an anomaly body (the
    # owner's decision of 14 December 2026).
    assert pieces and {found["kind"] for found in pieces} == {bc.SHELL_PIECE}
    assert all(found["properties"] for found in pieces)
    assert facts["characteristics"]["bodies"] == len(pieces) + len(deposits)
    assert facts["characteristics"]["models_unread"] == {}


def test_a_coincidence_volume_is_characterised_as_an_anomaly_body(tmp_path):
    """The ground a magnetic and a chargeable block share (2 by 5 by 4 cells: flattened, not a
    sheet, so a vertical plane weakly defined, two cells thick) is a geophysical anomaly body
    with its depth to base, read inside both models' depths of investigation, the magnetic model
    reading 0.06 SI in it; its magnetic shell's pieces, with the model's sensitivity ensemble,
    say how much of each every member holds."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from tests.test_body_coincidence import _view as coincidence_view

    facts, out = coincidence_view(tmp_path, ((7, 11), (4, 8), (6, 9)))
    scene = read_scene_payload(out / facts["html"])
    (body,) = [item for item in scene["bodies"] if item["quantity"] == "coincidence"]
    volume, found = body["coincidence"], body["coincidence"]["characteristics"]
    assert found["kind"] == bc.ANOMALY_BODY and (found["cells"], found["pieces"]) == (40, 1)
    assert (found["shape"], found["plane"]) == ("lenticular", "weakly defined")
    assert (found["shortest_to_middle"], found["dip_deg"], found["dip_class"]) == (
        0.5,
        90.0,
        "vertical",
    )
    assert found["true_thickness_m"] == pytest.approx(2 * 25.0)
    assert found["doi_basis"] == "both" and found["inside_doi_share"] == 1.0
    assert volume["depth_to_base_m"] > volume["depth_to_top_m"]
    read = {item["quantity"]: item for item in found["properties"] if item["run"] == "mag"}
    assert read["susceptibility"]["median"] == pytest.approx(0.06)
    shares = [
        found["ensemble_share"]
        for item in scene["bodies"]
        if item["quantity"] == "susceptibility" and not item.get("certainty")
        for found in (item.get("solid_pieces") or {}).get("characteristics") or []
        if found is not None
    ]
    assert shares and all(0.0 <= share <= 1.0 for share in shares)


def test_a_shells_pieces_say_how_they_move_with_the_level_and_the_depth_of_investigation(
    tmp_path,
):
    """A piece of a shell is read on the model cells it holds, those beyond the depth of
    investigation with them, and says what share of them lies inside it; and it gives the
    pieces of the shell's other level it shares cells with: the 0.02 SI shell's one piece,
    smaller and no shallower, for the 0.01 SI shell's, and the reverse."""

    from mining_pipeline.products.scene_compose import mask_cells
    from mining_pipeline.products.scene_solids import shell_cells
    from tests.test_scene_below_doi import _ground, _magnetic_shells

    shells = _magnetic_shells(tmp_path)
    cells: list = []
    record_doi_levels(shells, magnetic=0.2)
    shell_cells(shells, _ground, cells=cells)
    (low,), (high,) = (shell["solid_pieces"]["characteristics"] for shell in shells)
    assert len(cells) == 2 and cells[0][0] is low and len(cells[0][1]) == low["cells"]
    for shell, found in zip(shells, (low, high), strict=True):
        held, beyond, _, _ = mask_cells(shell["cell_mask"])
        assert found["kind"] == bc.SHELL_PIECE and found["pieces"] == 1
        assert found["cells"] == held.sum()
        assert found["inside_doi_share"] == pytest.approx(1.0 - beyond.sum() / held.sum())
    assert [item["level"] for item in low["levels"]] == [0.02]
    assert [item["level"] for item in high["levels"]] == [0.01]
    (other,) = low["levels"]
    record = shells[1]["solid_pieces"]
    assert other["pieces"] == 1 and other["volume_m3"] == record["cells"][0] * 20.0**3
    assert other["depth_to_top_m"] >= shells[0]["solid_pieces"]["depth_to_top_m"][0]
    assert high["levels"][0]["volume_m3"] > other["volume_m3"]


PAGE = r"""
const assert=require('node:assert/strict');
const slab={kind:'interpreted geological body',cells:540,cell_m:25,centroid_m:[274082.04,5013537.7,1824.3],axes_m:[403.3,307.6,38.6],
 shape:'tabular',equant:false,shortest_to_middle:0.13,plane:'defined',strike_deg:45,dip_deg:60,dip_direction_deg:135,dip_class:'steeply inclined',strike_length_m:403.1,
 down_dip_extent_m:307.3,true_thickness_m:29.3,plunge_deg:null,trend_deg:null,pieces:1,open_base_share:0.1,inside_doi_share:0.92,doi_basis:'reference_pair',
 other_doi_shares:{sensitivity:0.8},plane_spread_deg:[4,11],members:{count:9,present:8,kept_share:0.75},threshold_volume_ratio:4.2,threshold_extent_status:'below_large_change_criterion',
 variants:[{family:'cutoff',name:'cutoff p80',level:4.195,present:true,kept_share:1,depth_to_top_m:0,depth_to_base_m:219.5,volume_m3:8140625}],
 properties:[{quantity:'chargeability',unit:'mV/V',model:'IP_3D:IP3D',run:'ip-r1',cells:540,share:1,p10:6.547,median:7.05,p90:7.881},
  {quantity:'susceptibility',unit:'SI',model:'block_GROUND_B01:SCALAR',run:'mag-r4',cells:300,share:0.556,p10:0,median:0.0008874,p90:0.002294}]};
const lead={rank:1,model:'greisen',label:'Greisen Sn-W',barren:false,support_ratio_vs_barren:17.86,factor_text:'18',relative_weight:0.38};
const deposit={run:'r',target:'r IP3D-03',body:'IP3D-03',area:'BT-1',rank:2,ranked:20,method:'electrical',model:'m',level:12,unit:'mV/V',level_basis:'P90',
 cells:540,cell_m:25,volume_m3:8437500,depth_from_m:12.5,depth_to_m:376.6,leading:lead,top:lead,barren_weight:0.29,models:[lead],evidence:'positive',glow:'positive',
 barren_first:false,characteristics:slab};
const rows=details=>Object.fromEntries(details.rows);
const within=(details,title)=>Object.fromEntries(details.sections.find(s=>s.title===title).rows);
const english=SceneInspection.bodyDetails({deposit},32649);
assert.deepEqual(english.sections.map(s=>s.title),['How it is drawn','Deposit models','Geometry and orientation','Size','Physical properties',
 'Continuity and uncertainty','What this body is','Drawn from','Runs','Location']);
assert.deepEqual(english.rows.slice(-3),[['Orientation','Strike 045°, dip 60° towards 135°'],['True thickness','29 m'],
 ['Continuity','One connected piece; 92 % inside the depth of investigation']]);
assert.deepEqual(within(english,'Geometry and orientation'),{'Centroid coordinates (X, Y, Z)':'274,082, 5,013,537.7, 1,824.3 m',
 'Depth to top':'12.5 m','Depth to bottom':'376.6 m','Orientation':'Defined: shortest axis 0.13 of the middle','Strike azimuth':'045°',
 'Dip angle':'60°, steeply inclined','Dip direction':'135°',
 'Plunge and trend':'None: no span is 1.5 times the next, so it has no long axis'});
const size=within(english,'Size');
assert.equal(size['Strike length'],'403 m');assert.equal(size['Down-dip extent'],'307 m');assert.equal(size['Morphology'],'Tabular');
assert.equal(size['Principal spans'],'403 × 308 × 39 m, longest first');assert.equal(size['Volume'],'8,437,500 m³');
const table=english.sections.find(s=>s.title==='Physical properties').table;
assert.deepEqual(table.records[1],{property:'Magnetic susceptibility',median:'0.0008874 SI',range:'0–0.002294 SI',read:'300 (56 %)',model:'block_GROUND_B01:SCALAR',run:'mag-r4'});
const trust=within(english,'Continuity and uncertainty');
assert.equal(trust['Inside the depth of investigation'],'92 % of its cells, by the reference-pair depth of investigation');
assert.equal(trust['Inside the other depths of investigation'],'80 % by the sensitivity depth of investigation');
assert.equal(trust['Ensemble'],'8 of 9 members draw it, keeping a median 75 % of its cells');
assert.deepEqual(english.sections.find(s=>s.title==='Continuity and uncertainty').table.records[0],
 {variant:'Cutoff p80',level:'4.195',kept:'100 %',top:'0 m',base:'219.5 m',volume:'8,140,625 m³'});
assert.equal(within(english,'What this body is')['Class'],'Interpreted geological body');
assert.equal(SceneBodyCharacteristics.hoverLine(slab,{depth_to_top_m:12.5}),'Top 13 m · Strike 045°, dip 60° towards 135° · 29 m thick');
// A shell's piece with no plane and a vertical long axis says why it has neither.
const pipe={...slab,kind:'model shell piece',shape:'pipe-like',shortest_to_middle:0.9,plane:'not flattened',strike_deg:null,dip_deg:null,dip_direction_deg:null,dip_class:null,
 strike_length_m:null,down_dip_extent_m:null,true_thickness_m:null,plunge_deg:90,trend_deg:null,pieces:2,doi_basis:'sensitivity_doi_index at most 0.2',members:undefined,variants:undefined,ensemble_share:0.4,
 levels:[{level:0.05,pieces:1,depth_to_top_m:40,depth_to_base_m:120,volume_m3:15625},{level:0.1,pieces:0,depth_to_top_m:null,depth_to_base_m:null,volume_m3:0}]};
const pieces={cell_m:25,faces:[12],vertices:[8],cells:[540],depth_to_top_m:[0],depth_to_base_m:[300],vertical_extent_m:[300],mean_vertical_thickness_m:[300],
 plan_length_m:[60],plan_width_m:[60],long_axis_bearing_deg:[null],characteristics:[pipe]};
const shell=SceneInspection.bodyDetails({name:'mag',quantity:'susceptibility',level:0.01,unit:'SI',level_kind:'absolute',scope:'mag-r4: block',solid_pieces:pieces},32649,null,0);
const none='None: not flattened, its shortest axis 0.9 of the middle, so it has no plane';
assert.deepEqual(rows(shell).Orientation,none);assert.equal(rows(shell)['True thickness'],undefined);
// One row says why it has no plane; no row of the plane's is left to say so again.
assert.deepEqual(Object.keys(within(shell,'Geometry and orientation')),['Centroid coordinates (X, Y, Z)','Depth to top','Depth to bottom','Orientation','Plunge and trend']);
assert.equal(within(shell,'Geometry and orientation').Orientation,none);
assert.deepEqual(['Strike length','Down-dip extent','True thickness'].map(label=>within(shell,'Size')[label]),[undefined,undefined,undefined]);
assert.equal(rows(shell)['Continuity'],'2 groups of cells touching face to face; 92 % inside the depth of investigation');
assert.equal(within(shell,'Geometry and orientation')['Plunge and trend'],'90°, vertical: no trend');
assert.equal(within(shell,'Continuity and uncertainty')['Ensemble'],"Every member of its model's ensemble holds 40 % of its cells");
assert.equal(within(shell,'Continuity and uncertainty')['Inside the depth of investigation'],'92 % of its cells, by sensitivity_doi_index at most 0.2');
assert.deepEqual(shell.sections.find(s=>s.title==='Continuity and uncertainty').table.records,[{level:'0.05',pieces:'1',top:'40 m',base:'120 m',volume:'15,625 m³'},{level:'0.1',pieces:'None',top:'–',base:'–',volume:'–'}]);
assert.equal(within(shell,'What this body is')['Class'],'Model shell piece');
// A page written before 14 December 2026 classes a shell's piece a geophysical anomaly body.
const before=SceneInspection.bodyDetails({name:'mag',quantity:'susceptibility',level:0.01,unit:'SI',level_kind:'absolute',scope:'mag-r4: block',solid_pieces:{...pieces,characteristics:[{...pipe,kind:'geophysical anomaly body'}]}},32649,null,0);
assert.equal(within(before,'What this body is')['Class'],'Geophysical anomaly body');
assert.equal(SceneBodyCharacteristics.hoverLine(pipe,{depth_to_top_m:0}),'Top 0 m · No clear orientation');
// A flattened lens gives its plane, marked weakly defined with how flattened it is.
const lens={...slab,shape:'lenticular',shortest_to_middle:0.48,plane:'weakly defined'};
const weak=SceneInspection.bodyDetails({deposit:{...deposit,characteristics:lens}},32649);
assert.equal(rows(weak).Orientation,'Strike 045°, dip 60° towards 135°, weakly defined');
assert.equal(within(weak,'Geometry and orientation').Orientation,'Weakly defined: shortest axis 0.48 of the middle');
assert.equal(within(weak,'Geometry and orientation')['Dip angle'],'60°, steeply inclined');assert.equal(within(weak,'Size')['True thickness'],'29 m');
assert.equal(SceneBodyCharacteristics.hoverLine(lens,{depth_to_top_m:12.5}),'Top 13 m · Strike 045°, dip 60° towards 135°, weakly defined · 29 m thick');
// A level plane has no strike or dip direction, and a vertical one dips to neither side: the
// record holds none, and the page says why rather than print a bearing.
const flat={...slab,strike_deg:null,dip_deg:0,dip_direction_deg:null,dip_class:'horizontal',strike_length_m:null,down_dip_extent_m:null};
const level=SceneInspection.bodyDetails({deposit:{...deposit,characteristics:flat}},32649);
assert.equal(rows(level).Orientation,'Horizontal: no strike or dip direction');
assert.deepEqual(['Strike azimuth','Dip angle','Dip direction'].map(k=>within(level,'Geometry and orientation')[k]),['None: horizontal','0°, horizontal','None: horizontal']);
assert.deepEqual(['Strike length','Down-dip extent','True thickness'].map(k=>within(level,'Size')[k]),['None: horizontal','None: horizontal','29 m']);
const upright={...slab,dip_deg:90,dip_direction_deg:null,dip_class:'vertical'};
const wall=SceneInspection.bodyDetails({deposit:{...deposit,characteristics:upright}},32649);
assert.equal(rows(wall).Orientation,'Strike 045°, vertical');
assert.deepEqual(['Strike azimuth','Dip angle','Dip direction'].map(k=>within(wall,'Geometry and orientation')[k]),['045°','90°, vertical','Either side: vertical']);
assert.equal(within(wall,'Size')['Down-dip extent'],'307 m');
// A span from the highest cutoff to the lowest only where both sides were tested and the body is
// found at each; one side, a vanishing body and an untested bracket say so (GEO-05).
const across=status=>within(SceneInspection.bodyDetails({deposit:{...deposit,characteristics:{...slab,...status}}},32649),'Continuity and uncertainty')['Volume across the cutoffs'];
assert.equal(across({threshold_extent_status:'one_sided'}),'4.2 times across the cutoffs on one side of its level only: its edge on the other side was not tested');
assert.equal(across({threshold_volume_ratio:null,threshold_extent_status:'disappears'}),'None: it is absent at a tested cutoff, so its size is known only where it is found');
assert.equal(across({threshold_volume_ratio:null,threshold_extent_status:'not_tested'}),'Not tested: every cutoff coincides with its own level');
// In Mongolian: the owner's terms, and no English but the data names.
SceneI18n.set('mn');
const t=SceneI18n.t;
assert.deepEqual(['Centroid coordinates (X, Y, Z)','Depth to top','Depth to bottom','Strike azimuth','Dip angle','Dip direction','Strike length','Down-dip extent',
 'True thickness','Plunge and trend','Volume','Morphology','Magnetic susceptibility','Chargeability','Resistivity','Continuity','Tabular','Pipe-like','Lenticular','Irregular',
 'Geophysical anomaly body','Interpreted geological body','Model shell piece','horizontal','shallow dipping','moderately inclined','steeply inclined','very steep','vertical'].map(word=>t(word)),
 ['Төвийн координат (X, Y, Z)','Дээд хил хүртэлх гүн','Доод хил хүртэлх гүн','Суналын азимут','Уналын өнцөг','Уналын чиглэл','Суналын дагуух урт','Уналын дагуух урт',
  'Жинхэнэ зузаан','Шугаман тэнхлэгийн налуу ба чиглэл','Эзлэхүүн','Хэлбэр','Соронзон мэдрэх чадвар','Цэнэглэгдэх чадвар','Хувийн цахилгаан эсэргүүцэл','Үргэлжлэл',
  'Хавтан хэлбэртэй','Хоолой хэлбэртэй','Мэшил хэлбэртэй','Жигд бус хэлбэртэй','Геофизикийн гажлын биет','Геологийн тайллын биет','Загварын бүрхүүлийн хэсэг',
  'хэвтээ','бага уналтай','налуу','их уналтай','эгц уналтай','босоо']);
const data=/reference_pair|sensitivity_doi_index|sensitivity|block_GROUND_B01:SCALAR|IP_3D:IP3D|ip-r1|mag-r4|mV\/V|SI|JORC|P90|P10/g;
for(const details of [SceneInspection.bodyDetails({deposit},32649),SceneInspection.bodyDetails({deposit:{...deposit,characteristics:lens}},32649),
 SceneInspection.bodyDetails({deposit:{...deposit,characteristics:flat}},32649),SceneInspection.bodyDetails({deposit:{...deposit,characteristics:upright}},32649),SceneInspection.bodyDetails({name:'mag',quantity:'susceptibility',level:0.01,unit:'SI',scope:'mag-r4: block',solid_pieces:pieces},32649,null,0)]){
 const words=[...details.rows.flatMap(([label,item])=>[t(label),String(item)])];
 for(const s of details.sections.filter(s=>['Geometry and orientation','Size','Physical properties','Continuity and uncertainty','What this body is'].includes(s.title))){
  words.push(t(s.title),...(s.rows||[]).flatMap(([label,item])=>[t(label),String(item)]));
  if(s.table)words.push(...s.table.columns.map(([,label])=>t(label)),...s.table.records.flatMap(r=>Object.values(r).map(String)));
 }
 for(const text of words.filter(text=>!/^(mag|IP3D)/.test(text)))assert.ok(!/[A-Za-z]{3,}/.test(text.replace(data,'')),`left in English: ${text}`);
}
assert.equal(SceneBodyCharacteristics.hoverLine(slab,{depth_to_top_m:12.5}),'Дээд хил 13 m · Сунал 045°, унал 135° чиглэлд 60° · 29 m зузаан');
assert.equal(SceneBodyCharacteristics.hoverLine(lens,{depth_to_top_m:12.5}),'Дээд хил 13 m · Сунал 045°, унал 135° чиглэлд 60°, сул тодорхойлогдсон · 29 m зузаан');
assert.equal(across({threshold_volume_ratio:null,threshold_extent_status:'disappears'}),'Байхгүй: шалгасан хязгаарт биет илрээгүй тул хэмжээ нь зөвхөн илэрсэн түвшиндээ мэдэгдэнэ');
assert.equal(across({threshold_extent_status:'one_sided'}),'түвшнийхээ зөвхөн нэг талын хязгааруудын хооронд 4.2 дахин: нөгөө талын хил нь шалгагдаагүй');
assert.equal(SceneBodyCharacteristics.hoverLine(flat,{depth_to_top_m:12.5}),'Дээд хил 13 m · Хэвтээ: сунал ба уналын чиглэлгүй · 29 m зузаан');
assert.equal(SceneBodyCharacteristics.hoverLine(upright,{depth_to_top_m:12.5}),'Дээд хил 13 m · Сунал 045°, босоо · 29 m зузаан');
assert.equal(t('Weakly defined: shortest axis {0} of the middle'),'Сул тодорхойлогдсон: хамгийн богино тэнхлэг нь дунд тэнхлэгийн {0}');
"""


def test_a_bodys_details_give_its_characteristics_in_both_languages(tmp_path):
    """A body's details give its characteristics in the owner's groups and terms: a deposit body
    with a plane leads with its orientation, true thickness and continuity, a shell's piece with
    none says why, and in Mongolian every word is the owner's or the dictionary's."""

    from tests.helpers.browser import require_node, run_node, viewer_scripts

    node = require_node("a body's characteristics")
    scripts = viewer_scripts("scene_inspection.js", "scene_body_characteristics.js")
    run_node(node, tmp_path, scripts + PAGE, name="characteristics.cjs", timeout=20)


def test_a_rod_descending_east_trends_east():
    """The review of 10 December 2026: a rod descending east at 30 degrees gave trend 270."""

    points = _lattice(220.0)
    axis = np.array((math.cos(math.radians(30.0)), 0.0, -math.sin(math.radians(30.0))))
    along = points @ axis
    across = np.linalg.norm(points - np.outer(along, axis), axis=1)
    rod = points[(np.abs(along) <= 200.0) & (across <= 15.0)]
    found = bc.of_cells(rod, CELL)
    assert found["shape"] == "pipe-like"
    assert (found["plunge_deg"], found["trend_deg"]) == pytest.approx((30.0, 90.0), abs=1.0)


def test_a_level_rod_has_an_axial_bearing():
    points = _lattice(220.0)
    rod = points[(np.abs(points[:, 0]) <= 200.0) & (np.hypot(points[:, 1], points[:, 2]) <= 15.0)]
    found = bc.of_cells(rod, CELL)
    assert found["plunge_deg"] == pytest.approx(0.0, abs=0.1)
    assert found["trend_deg"] == pytest.approx(90.0, abs=0.1)
