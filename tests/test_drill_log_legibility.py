"""The original source fields must remain readable in a narrow scene sidebar."""

import html
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from mining_pipeline.products.scene_browser import render_scene_html


def test_point_source_table_keeps_headers_and_first_record_visible_with_horizontal_scroll(tmp_path):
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
            pytest.fail("CI requires Chromium to validate source table legibility")
        pytest.skip("A local Chromium browser is required for source table legibility")
    source_notes = (
        "ProviderError1s is instrument precision; screeningbound3timeserror is not vendorLOD or full analytical uncertainty. "
        + "Original worksheet/cell context retained. " * 50
    )
    row = {
        "depth_m": 19.1,
        "value": 68,
        "raw_value": "68",
        "sample_id": "ZHDH2601-19.1",
        "reported_error": 4,
        "error_unit": "ppm",
        "lod": 12,
        "lod_unit": "ppm",
        "reported_unit": "PPM",
        "source": "raw/ZHDH2601_Core_pXRF_Vanta.csv",
        "source_sha256": "a" * 64,
        "source_locator": "csv record20:Cu Concentration;Cu Error1s",
        "method": "Vanta GeoChem(3)",
        "depth_basis": "Printed source log declares name suffix as depth in metres",
        "notes": source_notes,
    }
    document = {
        "project": "Local source table",
        "run_id": "layout-literal",
        "status": "ILLUSTRATIVE",
        "method": "drill_log",
        "coordinate_mode": "local_hole",
        "coordinate_basis": "Local illustrative path; actual collar/CRS/RL/north unknown",
        "epsg": None,
        "origin": [0, 0, -30],
        "bounds": {"emin": -30, "emax": 5, "nmin": -30, "nmax": 5, "zmin": -65, "zmax": 5},
        "view_span_m": 90,
        "surface_elevation_m": 0,
        "bodies": [],
        "geology": [],
        "surfaces": [],
        "overlays": [],
        "terrain": None,
        "boundary": [],
        "drillholes": [
            {
                "id": "ZHDH2601",
                "kind": "current",
                "coordinate_mode": "local_hole",
                "e": 0,
                "n": 0,
                "z": 0,
                "e1": -23.33452377915607,
                "n1": -23.33452377915607,
                "z1": -57.15767664977295,
                "depth_m": 66,
                "path_basis": "Illustrative local225/60, not surveyed",
                "point_logs": [
                    {
                        "key": "vantaCu",
                        "label": "Vanta Cu",
                        "unit": "ppm",
                        "type": "numeric",
                        "points": [
                            row,
                            row
                            | {
                                "value": 70,
                                "raw_value": "70",
                                "source_locator": "csv record21:Cu Concentration;Cu Error1s",
                            },
                        ],
                    }
                ],
            }
        ],
    }
    page = render_scene_html(document)
    checks = r"""
window.addEventListener('load',()=>setTimeout(()=>{
const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
try {
draw();inspector.inspect('point:0');
const inspectorPanel=document.querySelector('#feature-inspector'),container=inspectorPanel.querySelector('.inspection-table'),table=container.querySelector('table');
const header=table.querySelector('thead').getBoundingClientRect(),first=table.querySelector('tbody tr').getBoundingClientRect(),viewport=container.getBoundingClientRect();
const widths=[...table.querySelectorAll('th')].map(cell=>cell.getBoundingClientRect().width);
result.metrics={columns:widths.length,header_height:header.height,viewport_height:viewport.height,first_record_top:first.top-viewport.top,first_record_height:first.height,min_cell_width:Math.min(...widths),scroll_width:container.scrollWidth,client_width:container.clientWidth};
check(widths.length===16,'all original point source fields retained');
check(header.height<100&&header.height<viewport.height/2,'source headers consume visible records: '+JSON.stringify(result.metrics));
check(first.top>=viewport.top&&first.bottom<=viewport.bottom,'first full source record is visible below headers');
check(widths.every(width=>width>=70),'source quantities have meaningful cell widths');
check(container.scrollWidth>container.clientWidth+200,'wide point source table scrolls horizontally rather than crushing columns');
const notesCell=table.querySelector('tbody td[data-field="notes"]'),note=notesCell?.querySelector('details');
check(note&&!note.open&&note.textContent.includes('Original worksheet/cell context retained.'),'long source notes remain available in a collapsed readable cell');
check(note.querySelector('div').textContent===drillLogData.point_tracks[0].points[0].records[0].notes,'full source notes retained exactly');
note.open=true;
check(notesCell.getBoundingClientRect().width<=420&&notesCell.scrollWidth<=notesCell.clientWidth+1,'expanded notes wrap inside a bounded source cell');
note.open=false;
check(table.querySelectorAll('tbody tr').length===2&&table.textContent.includes('68')&&table.textContent.includes('70')&&table.textContent.includes('a'.repeat(64))&&table.textContent.includes('csv record21:Cu Concentration;Cu Error1s'),'all repeated raw source evidence remains available');
container.scrollLeft=container.scrollWidth;
check(container.scrollLeft>0,'operator can reach the last source fields');
check(gl.getError()===0,'table inspection preserves actual rendered viewer');result.passed=true;
}catch(error){result.error=String(error);}
const output=document.createElement('pre');output.id='layout-result';output.textContent=JSON.stringify(result);document.body.append(output);
},60));
"""
    page = page.replace(
        "window.addEventListener('resize',draw);draw();",
        checks + "window.addEventListener('resize',draw);draw();",
    )
    path = tmp_path / "legibility.html"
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
        r'<pre id="layout-result">(.*?)</pre>', result.stdout.decode("utf8", errors="replace")
    )
    assert match, result.stderr.decode("utf8", errors="replace")[-2000:]
    report = json.loads(html.unescape(match.group(1)))
    (tmp_path / "layout-metrics.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf8"
    )
    assert report.get("passed") is True, report
