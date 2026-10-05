"""Point observations retain depth support without inventing assay intervals."""

import copy
import html
import json
import math
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from mining_pipeline.core.drilling.interval_logs import build_scene_logs
from mining_pipeline.products.scene_browser import render_scene_html


def scene(points, **hole_changes):
    toe = -100 / (2 * math.sqrt(2))
    return {
        "coordinate_mode": "local_hole",
        "coordinate_basis": "Illustrative local metre axes; actual collar, CRS, RL and north reference unconfirmed",
        "project": "ZHDH2601 log",
        "method": "drill_log",
        "epsg": None,
        "origin": [0, 0, -40],
        "bounds": {"emin": -60, "emax": 10, "nmin": -60, "nmax": 10, "zmin": -100, "zmax": 5},
        "view_span_m": 130,
        "surface_elevation_m": 0,
        "bodies": [],
        "geology": [],
        "surfaces": [],
        "overlays": [],
        "boundary": [],
        "terrain": None,
        "run_id": "literal-test",
        "status": "ILLUSTRATIVE LOCAL LOG",
        "drillholes": [
            {
                "id": "ZHDH2601",
                "label": "ZHDH2601",
                "kind": "current",
                "coordinate_mode": "local_hole",
                "e": 0,
                "n": 0,
                "z": 0,
                "e1": toe,
                "n1": toe,
                "z1": -50 * math.sqrt(3),
                "depth_m": 100,
                "display_extent_m": 100,
                "depth_extent_basis": "Logged display extent, not an end-of-hole declaration",
                "path_basis": "Illustrative straight local225deg/dip60deg; north reference unknown; no measured survey",
                "elevation_basis": "Relative origin0m, not surveyed RL",
                "point_logs": [
                    {
                        "key": "vanta_Cu_ppm",
                        "label": "Vanta Cu",
                        "unit": "ppm",
                        "instrument": "Vanta",
                        "type": "numeric",
                        "points": points,
                    }
                ],
                **hole_changes,
            }
        ],
    }


def test_public_point_support_repeats_raw_censoring_and_lineage_are_preserved():
    rows = [
        {
            "depth_m": 20,
            "value": 12,
            "raw_value": "12",
            "sample_id": "020",
            "source": "Vanta.csv",
            "source_sha256": "a" * 64,
            "source_locator": "CSV record2/Cu",
            "reported_error": 0.8,
            "depth_basis": "Printed log identifies sample number as depth",
        },
        {
            "depth_m": 20,
            "value": 18,
            "raw_value": "18",
            "sample_id": "020 repeat",
            "source_locator": "CSV record3/Cu",
        },
        {"depth_m": 30, "value": None, "raw_value": "<LOD", "qualifier": "<LOD", "lod": 4.2},
        {"depth_m": 50, "value": 0, "raw_value": "0", "reported_error": "not declared"},
    ]
    original = copy.deepcopy(rows)
    data = build_scene_logs(scene(rows))
    assert not data["tracks"]
    points = data["point_tracks"][0]["points"]
    assert [p["depth_m"] for p in points] == [20, 30, 50]
    assert points[0]["status"] == "repeat" and points[0]["value"] is None
    assert [r["value"] for r in points[0]["records"]] == [12, 18]
    assert points[0]["records"][0]["source_sha256"] == "a" * 64
    assert points[0]["records"][0]["source_locator"] == "CSV record2/Cu"
    assert points[0]["records"][0]["reported_error"] == 0.8
    assert points[1]["status"] == "qualified" and points[1]["value"] is None
    assert points[1]["records"][0]["lod"] == 4.2
    assert points[2]["value"] == 0
    assert all("from_m" not in point and "to_m" not in point for point in points)
    channel = data["channels"][0]
    assert channel["support"] == "point" and channel["minimum"] == 0 and channel["maximum"] == 18
    assert rows == original


def test_point_positions_match_independent_straight225_degree60_dip_geometry():
    data = build_scene_logs(scene([{"depth_m": 20, "value": 5}]))
    position = data["point_tracks"][0]["points"][0]["point"]
    assert position == pytest.approx([-5 * math.sqrt(2), -5 * math.sqrt(2), -10 * math.sqrt(3)])
    assert math.dist(position, [0, 0, 0]) == pytest.approx(20)


def test_unlocated_points_keep_source_records_and_never_use_ground_zero():
    data = build_scene_logs(
        scene(
            [
                {"depth_m": 5, "value": 12, "source_locator": "sheet row2"},
                {"depth_m": None, "value": 2, "raw_value": "2"},
            ],
            z=None,
        )
    )
    points = data["point_tracks"][0]["points"]
    assert all(p["point"] is None for p in points)
    assert points[0]["records"][0]["source_locator"] == "sheet row2"
    assert points[1]["depth_m"] is None
    assert {issue["reason"] for issue in data["issues"]} == {
        "unlocated_point",
        "unknown_point_depth",
    }


@pytest.mark.parametrize("depth", [-1, float("nan"), 101])
def test_invalid_or_outside_depth_is_reported_not_rendered(depth):
    data = build_scene_logs(
        scene([{"depth_m": depth, "value": 5, "source_locator": "literal row"}])
    )
    assert not data["point_tracks"]
    assert data["issues"][0]["reason"] in {"invalid_point", "outside_recorded_depth"}


@pytest.mark.parametrize(
    "field", ["bodies", "geology", "surfaces", "overlays", "boundary", "terrain"]
)
def test_local_hole_view_cannot_claim_map_models_or_terrain(field):
    document = scene([])
    document[field] = {"source": "map"} if field == "terrain" else [{"source": "map"}]
    with pytest.raises(ValueError, match="local.*(overlay|terrain|model|spatial)"):
        render_scene_html(document)


def test_local_browser_payload_preserves_point_data_and_explicit_unlocated_geometry():
    document = scene(
        [
            {
                "depth_m": 30,
                "value": None,
                "raw_value": "<LOD",
                "qualifier": "<LOD",
                "source_locator": "literal source",
            }
        ]
    )
    page = render_scene_html(document)
    match = re.search(
        r'<script id="drill-log-data" type="application/json">(.*?)</script>', page, re.S
    )
    assert match is not None
    data = json.loads(match.group(1))
    assert data["point_tracks"][0]["points"][0]["records"][0]["raw_value"] == "<LOD"
    assert data["channels"][0]["support"] == "point"
    assert "const localHole" in page
    assert "Illustrative local hole" in page
    assert "Relative origin" in page


def test_point_details_show_raw_lod_error_unknown_units_and_all_repeats(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.fail("Node is required to verify point-log detail contract")
    source = Path(__file__).parents[1] / "src/mining_pipeline/products/scene_drill_logs.js"
    script = tmp_path / "point-details.cjs"
    script.write_text(
        source.read_text(encoding="utf8")
        + r"""
const assert=require('node:assert/strict');
const hole={id:'ZHDH2601',path_basis:'Illustrative225/60 local path',elevation_basis:'Origin0, RL unknown'};
const channel={key:'bruker_Cu',label:'Bruker Cu',unit:'',type:'numeric',support:'point'};
const point={depth_m:19.1,status:'repeat',value:null,records:[{depth_m:19.1,value:null,raw_value:'<LOD',qualifier:'<LOD',reported_error:'raw error',lod:4.2,source:'Book.xlsx',source_locator:'Sheet!M2',source_sha256:'a'.repeat(64),method:'pXRF'},{depth_m:19.1,value:8,raw_value:'8',source_locator:'Sheet!M3'}]};
const details=SceneDrillLogs.pointDetails(hole,channel,point);
assert.equal(Object.fromEntries(details.rows)['Support'],'Point observation; no interval grade or true width');
assert.equal(Object.fromEntries(details.rows)['Units'],'Unknown — no conversion applied');
const records=details.sections[0].table.records;
assert.equal(records.length,2);assert.equal(records[0].raw_value,'<LOD');assert.equal(records[0].reported_error,'raw error');assert.equal(records[0].source_locator,'Sheet!M2');assert.equal(records[0].source_sha256,'a'.repeat(64));assert.equal(records[0].lod,4.2);
assert.ok(!('from_m' in records[0])&&!('to_m' in records[0]));
""",
        encoding="utf8",
    )
    result = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_point_channels_do_not_merge_instruments_or_incompatible_units():
    document = scene([{"depth_m": 20, "value": 10}])
    second = copy.deepcopy(document["drillholes"][0])
    second["id"] = "H2"
    second["point_logs"][0]["unit"] = "%"
    document["drillholes"].append(second)
    with pytest.raises(ValueError, match="incompatible log definitions"):
        build_scene_logs(document)
    second["point_logs"][0].update(key="bruker_Cu_unknown", unit="", instrument="Bruker")
    data = build_scene_logs(document)
    assert [(c["key"], c["unit"], c["instrument"]) for c in data["channels"]] == [
        ("vanta_Cu_ppm", "ppm", "Vanta"),
        ("bruker_Cu_unknown", "", "Bruker"),
    ]


def test_open_geological_boundary_is_not_extended_to_end_of_hole():
    document = scene([])
    document["drillholes"][0]["logs"] = [
        {
            "key": "geology",
            "label": "Recorded geological intervals",
            "unit": "",
            "type": "categorical",
            "intervals": [{"from_m": 66, "to_m": None, "value": "Open lower contact"}],
        }
    ]
    document["drillholes"][0]["point_logs"] = [
        {
            "key": "geological_event",
            "label": "Recorded geological boundary",
            "type": "categorical",
            "points": [
                {
                    "depth_m": 66,
                    "value": "Open lower contact",
                    "method": "Boundary/event only; interval end unrecorded",
                }
            ],
        }
    ]
    data = build_scene_logs(document)
    assert data["tracks"] == [] and data["issues"][0]["reason"] == "invalid_interval"
    assert data["point_tracks"][0]["points"][0]["depth_m"] == 66
    assert "to_m" not in data["point_tracks"][0]["points"][0]


def test_browser_selects_actual_point_markers_and_keeps_local_unknowns_visible(tmp_path):
    browser = next(
        (
            path
            for path in (
                "C:/Program Files/Google/Chrome/Application/chrome.exe",
                "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
                "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
            )
            if Path(path).is_file()
        ),
        None,
    )
    if browser is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires a local Chromium browser for actual point picking")
        pytest.skip("A local Chromium browser is required for actual point picking")
    document = scene(
        [
            {
                "depth_m": 20,
                "value": 12,
                "raw_value": "12",
                "source_locator": "Vanta row2/Cu",
                "reported_error": 0.8,
            },
            {"depth_m": 20, "value": 18, "raw_value": "18", "source_locator": "Vanta row3/Cu"},
            {"depth_m": 30, "value": None, "raw_value": "<LOD", "qualifier": "<LOD", "lod": 4.2},
        ]
    )
    document["drillholes"][0]["point_logs"].append(
        {
            "key": "bruker_Cu_unknown",
            "label": "Bruker Cu",
            "unit": "",
            "type": "numeric",
            "instrument": "Bruker",
            "points": [
                {
                    "depth_m": None,
                    "value": None,
                    "raw_value": "<LOD",
                    "qualifier": "<LOD",
                    "reported_error": "source error",
                    "source_locator": "Native sheet!M51",
                    "source_sha256": "b" * 64,
                }
            ],
        }
    )
    page = render_scene_html(document)
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
try {
draw();check(drillLogs.meshes.length===2&&drillLogs.meshes.every(m=>m.mode===gl.TRIANGLES),'point observations have isolated marker meshes, never intervals');
const selector=document.querySelector('#drill-log-channel'),legend=document.querySelector('#drill-log-legend');
check(legend.textContent.includes('Point observations only')&&legend.textContent.includes('Repeated point'),'point support legend');
const point=drillLogData.point_tracks[0].points[0].point,screen=project(...point);
check(inspector.pick(screen.x,screen.y)?.key==='point:0','actual point GPU pick');
inspector.inspect('point:0');const details=document.querySelector('#feature-inspector');
check(details.textContent.includes('Point observation; no interval grade or true width')&&details.textContent.includes('Vanta row2/Cu')&&details.textContent.includes('Vanta row3/Cu')&&details.textContent.includes('0.8'),'all repeated raw source observations pickable');
selector.value='bruker_Cu_unknown';selector.dispatchEvent(new Event('change'));
check(details.hidden,'changed channel clears selected point');
check(drillLogs.meshes.length===0&&legend.textContent.includes('Units unknown')&&legend.textContent.includes('1 unlocated source observations')&&legend.textContent.includes('Native sheet!M51')&&legend.textContent.includes('<LOD')&&legend.textContent.includes('source error')&&legend.textContent.includes('b'.repeat(64)),'unlocated records remain browsable with complete evidence');
check(!document.querySelector('#coords').textContent.includes('EPSG:')&&document.querySelector('#coords').textContent.includes('LOCAL metres')&&document.querySelector('#hud').textContent.includes('no licence or model alignment'),'local view never claims projected location');
inspector.inspect('hole:0');check(details.textContent.includes('Logged display extent')&&details.textContent.includes('not an end-of-hole declaration')&&details.textContent.includes('Relative Z (not RL)')&&!details.textContent.includes('EPSG:'),'collar remains illustrative, not elevation authority');
selector.value='vanta_Cu_ppm';selector.dispatchEvent(new Event('change'));draw();
check(inspector.pick(screen.x,screen.y)?.key==='point:0','point picking restored after channel change');
showHoles=false;draw();check(!inspector.pick(screen.x,screen.y)?.key.startsWith('point:'),'hidden point layer cannot be picked');
check(gl.getError()===0,'point rendering/picking restores GL state');result.passed=true;
}catch(error){result.error=String(error);}
const out=document.createElement('pre');out.id='point-result';out.textContent=JSON.stringify(result);document.body.append(out);
},60));
"""
    page = page.replace(
        "window.addEventListener('resize',draw);draw();",
        checks + "window.addEventListener('resize',draw);draw();",
    )
    path = tmp_path / "point-view.html"
    path.write_text(page, encoding="utf8")
    result = subprocess.run(
        [
            browser,
            "--headless",
            "--no-sandbox",
            "--no-first-run",
            "--enable-unsafe-swiftshader",
            "--use-angle=swiftshader",
            f"--user-data-dir={tmp_path / 'browser'}",
            "--window-size=1200,900",
            "--virtual-time-budget=3000",
            "--dump-dom",
            path.as_uri(),
        ],
        capture_output=True,
        timeout=50,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    match = re.search(
        r'<pre id="point-result">(.*?)</pre>', result.stdout.decode("utf8", errors="replace")
    )
    assert match, result.stderr.decode("utf8", errors="replace")[-2000:]
    report = json.loads(html.unescape(match.group(1)))
    assert report == {"passed": True}, report
