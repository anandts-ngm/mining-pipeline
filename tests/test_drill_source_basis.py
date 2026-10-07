import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from mining_pipeline.engine.workflows.drill_logs import execute
from mining_pipeline.products.scene_update import SceneDocument


def _source(tmp_path, *, explicit_path=False):
    original = {
        "epsg": 32649,
        "origin": [685524, 5452380.7, 877],
        "drillholes": [
            {
                "id": "DDH-01",
                "kind": "proposed",
                "e": 685396,
                "n": 5452500,
                "z": 874,
                "e1": 685346,
                "n1": 5452500,
                "z1": 787.3974596215561,
                "depth_m": 100,
                "path_basis": "Straight planned design",
            }
        ],
    }
    hole = {
        "id": "ZHDH2601",
        "e": 685524,
        "n": 5452380.7,
        "z": 877,
        "depth_m": 110.6,
        "position_basis": "Logged collar; source CRS unrecorded; assumed EPSG:32649",
        "elevation_basis": "DEM sample 877 m; surveyed RL and datum unrecorded",
        "survey_record": "Logged 225/60; north reference unknown; no downhole survey; complete run 109.4 m, boxes 110.6 m, no EOH declaration",
        "surveys": [{"depth_m": 0, "azimuth_deg": 225, "dip_deg_below_horizontal": 60}],
        "azimuth_reference": "grid",
    }
    if explicit_path:
        hole["path_basis"] = (
            "Conditional display using the logged collar tangent; deviation unknown"
        )
    source = tmp_path / "base.html"
    source.write_text('<script id="scene">' + json.dumps(original) + "</script>", encoding="utf8")
    specification = tmp_path / "logs.json"
    specification.write_text(json.dumps({"epsg": 32649, "holes": [hole]}), encoding="utf8")
    return source, specification, original, hole


@pytest.mark.parametrize("explicit_path", [False, True])
@pytest.mark.parametrize("surveyed", [False, True])
def test_log_workflow_preserves_source_trajectory_authority_and_plan(
    tmp_path, explicit_path, surveyed
):
    source, spec, original, supplied = _source(tmp_path, explicit_path=explicit_path)
    if surveyed:
        supplied.update(
            position_basis="Surveyed collar EPSG:32649",
            elevation_basis="Surveyed RL with declared datum",
            survey_record="Measured grid-north survey stations recorded by the field survey",
        )
        spec.write_text(json.dumps({"epsg": 32649, "holes": [supplied]}), encoding="utf8")
    output = tmp_path / "result.html"
    execute(source, output, specification=spec)
    text = output.read_text(encoding="utf8")
    document = SceneDocument(text)
    result = json.loads(text[document.start : document.end])
    assert result["drillholes"][0] == original["drillholes"][0]
    field = result["drillholes"][1]
    for key in ("position_basis", "elevation_basis", "survey_record", "surveys"):
        assert field[key] == supplied[key]
    if explicit_path:
        assert field["path_basis"] == supplied["path_basis"]
    else:
        assert supplied["survey_record"] in field["path_basis"]
    assert "last measured direction" not in field["path_basis"]


def test_browser_drill_and_log_picks_expose_source_spatial_authority(tmp_path):
    node = shutil.which("node")
    if node is None:
        if os.environ.get("MINING_PIPELINE_REQUIRE_BROWSER") == "1":
            pytest.fail("CI requires Node for public source-detail checks")
        pytest.skip("Node is unavailable")
    products = Path(__file__).parents[1] / "src/mining_pipeline/products"
    _, _, original, hole = _source(tmp_path)
    hole.update(kind="current", path_basis="Conditional display; no deviation survey")
    checks = f"""
const assert=require('node:assert/strict');
const hole={json.dumps(hole)};
const plan={json.dumps(original["drillholes"][0])};
const record={{from_m:66,to_m:67.5,value:'granodiorite',records:[{{from_m:66,to_m:67.5,value:'granodiorite'}}],status:'value',points:[[0,0,0],[1,1,-1]]}};
const point={{depth_m:71.1,records:[{{depth_m:71.1,value:349,raw_value:'349',source_sha256:'a'.repeat(64)}}]}};
const details=[SceneInspection.drillDetails(hole,32649),SceneDrillLogs.details(hole,{{label:'Lithology',unit:''}},record),SceneDrillLogs.pointDetails(hole,{{label:'Vanta Cu',unit:'ppm'}},point)];
for(const detail of details){{
 const text=JSON.stringify(detail);
 for(const key of ['position_basis','elevation_basis','survey_record'])assert.ok(text.includes(hole[key]),key+' must remain visible on every pick');
 assert.ok(text.includes('Conditional display'));
}}
const planned=SceneInspection.drillDetails(plan,32649);
assert.ok(planned.subtitle.includes('Planned drill hole'));
assert.equal(JSON.stringify(hole),{json.dumps(json.dumps(hole, separators=(",", ":")))});
"""
    script = tmp_path / "details.cjs"
    script.write_text(
        (products / "scene_inspection.js").read_text(encoding="utf8")
        + (products / "scene_drill_logs.js").read_text(encoding="utf8")
        + checks,
        encoding="utf8",
    )
    result = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_native_projected_drill_pick_displays_source_spatial_authority(tmp_path, monkeypatch):
    from mining_pipeline.products.scene_native import NativeScene
    from mining_pipeline.products.scene_viewer import scene_plotter

    _, _, _, hole = _source(tmp_path)
    hole.update(kind="current", path_basis="Conditional display; no deviation survey")
    scene = {"epsg": 32649, "origin": [685524, 5452380.7, 877], "drillholes": [hole]}
    source = tmp_path / "scene.json"
    source.write_text(json.dumps(scene), encoding="utf8")
    captured = {}

    class Plotter:
        def add_text(self, text, **kwargs):
            captured["text"] = text

        def render(self):
            pass

    def plotter(native, **kwargs):
        captured["native"] = native
        captured["on_pick"] = kwargs["on_pick"]
        return Plotter()

    monkeypatch.setattr(NativeScene, "plotter", plotter)
    scene_plotter(source, off_screen=True)
    native = captured["native"]
    record = native.pick("drillholes:0", [hole["e"], hole["n"], hole["z"]])
    assert record["geometry_authority"] == "display_only"
    captured["on_pick"](record)
    text = " ".join(captured["text"].split())
    for key in ("position_basis", "elevation_basis", "survey_record"):
        assert hole[key] in text
