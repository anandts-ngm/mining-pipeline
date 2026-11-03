"""A compact layer tree keeps the full scientific qualifications one click away, offline."""

import copy
import json

import numpy as np

from mining_pipeline.core.datasets.scene_transport import SceneDocument
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import png_data_uri
from tests.helpers.browser import browser_result, require_browser
from tests.helpers.scenes import _scene


def test_sidebar_keeps_exact_notes_behind_about_and_layers_in_compact_groups(tmp_path):
    browser = require_browser("sidebar keeps exact notes behind About and layers in compact groups")
    scene = _scene()
    scene["scene_notes"] = [
        'Source text <img src=x onerror="window.sourceExecuted=true"> & </script> "quoted"',
        "Actual surveyed collar RL and vertical datum are unknown; design scenario only.",
        *[
            f"Qualification {i}: " + "source support and uncertainty remain unvalidated. " * 5
            for i in range(30)
        ],
    ]
    scene["status"] = "DIAGNOSTIC MODEL CONTEXT"
    scene["bodies"][0]["planning_excluded"] = True
    scene["bodies"][0]["depth_to_top_m"] = 30.0
    scene["bodies"][0]["doi_constrained_fraction"] = 0.25
    scene["bodies"][0]["scientific_metadata"] = {"decision_use": "diagnostic_only"}
    scene["surfaces"] = [
        {
            "name": "Qualified original acquisition with immutable source band identity " * 20,
            "extent": [-100, -100, 100, 100],
            "image": png_data_uri(np.zeros((2, 2, 3), dtype=np.uint8)),
            "legend": {
                "kind": "scalar",
                "minimum": 0,
                "maximum": 1,
                "units": "source units unknown",
                "note": "Display stretch only; source wavelength is not a mineral identification.",
            },
            "qualification": "diagnostic context only",
            "scientific_metadata": {"band": "SWIR-6", "wavelength_um": [2.185, 2.225]},
        }
    ]
    scene["overlays"] = [
        {
            "name": "Original mapped context",
            "visible_default": False,
            "classes": [
                {"key": "source", "colour": [0.5, 0.6, 0.7], "label": "Source", "count": 1}
            ],
            "rings": [
                {
                    "key": "source",
                    "pts": [[-40, -40], [-20, -40], [-20, -20]],
                    "attrs": {"_source_id": "original"},
                }
            ],
        }
    ]
    original = copy.deepcopy(scene)
    page = render_scene_html(scene)
    document = SceneDocument(page)
    assert json.loads(page[document.start : document.end]) == original
    checks = r"""
(() => {
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 try{
  const original=JSON.stringify(S),about=document.getElementById('about'),qual=document.getElementById('scene-qualifications');
  check(about?.tagName==='DIALOG'&&!about.open&&qual&&about.contains(qual),'Scientific qualifications are not kept behind About');
  const notes=Array.from(qual.querySelectorAll('[data-scene-note]'));
  check(JSON.stringify(notes.map(node=>node.textContent))===JSON.stringify(S.scene_notes),'Exact source notes or order changed');
  check(notes.every(node=>!node.checkVisibility()),'Closed qualification text is still displayed');
  check(!hud.querySelector('img')&&!about.querySelector('img')&&!window.sourceExecuted,'Source text became executable markup');
  check(hud.scrollWidth<=hud.clientWidth+1,'Long raster option creates horizontal sidebar overflow');
  check(document.getElementById('drape').options[0].textContent===S.surfaces[0].name,'Long raster option name was truncated or rewritten');
  check(document.getElementById('drape').checkVisibility(),'The ground image choice is not shown when the view opens');
  check(!document.getElementById('scene-status-cue'),'A planning exclusion banner is back in the layer list');
  const context=document.getElementById('layers-context');
  check(context?.tagName==='DETAILS'&&!context.open,'Outline layers are not initially compact');
  const heading=context.querySelector(':scope > summary');heading.focus();check(document.activeElement===heading,'Layer group summary cannot receive keyboard focus');heading.click();check(context.open,'Layer group does not open');
  check(hud.scrollWidth<=hud.clientWidth+1,'Opening layer controls creates horizontal sidebar overflow');
  const body=document.querySelector('input[data-i="0"]');
  check(!visible[0]&&!body.checked,'A diagnostic shell no one chose to show opens visible');
  check(!body.closest('label').textContent.includes('Excluded'),'The layer list repeats the planning exclusion');
  check(body.closest('label').textContent.includes('top 30 m below ground'),'Body depth lost its vertical reference');
  check(body.closest('label').textContent.includes('within DOI 25%'),'Body support fraction lost its DOI basis');
  body.checked=true;body.dispatchEvent(new Event('change'));check(visible[0],'Body checkbox no longer enables the body');
  inspector.inspect('body:0');check(!panel.hidden&&panel.textContent.includes('Excluded from planning'),'The details lost the planning exclusion');
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));check(panel.hidden,'Closing the details leaves an empty panel open');
  body.checked=false;body.dispatchEvent(new Event('change'));check(!visible[0],'Body checkbox no longer changes visibility');
  const overlay=document.querySelector('input[data-ov="0"]');overlay.checked=true;overlay.dispatchEvent(new Event('change'));
  check(overlayVisible[0]&&overlayBufs.length===1,'Mapped checkbox no longer enables the layer');
  overlay.checked=false;overlay.dispatchEvent(new Event('change'));check(!overlayVisible[0]&&overlayBufs.length===0,'Mapped checkbox no longer releases the layer');
  const source=document.querySelector('#surface-legend details');check(source&&!source.open,'Full raster qualification is not disclosed');
  source.querySelector('summary').click();check(source.textContent.includes('SWIR-6')&&source.textContent.includes('2.185')&&source.textContent.includes(S.surfaces[0].legend.note),'Band metadata or original legend qualification lost');
  document.getElementById('about-open').click();check(about.open&&notes[0].checkVisibility(),'Scientific notes cannot be opened');
  document.getElementById('about-close').click();check(!about.open,'Scientific notes cannot be closed again');
  inspector.inspect('hole:0');const feature=document.getElementById('feature-inspector');
  check(!feature.hidden,'Feature inspector no longer opens');
  check(JSON.stringify(S)===original,'Sidebar interaction mutated the scientific scene');
  check(gl.getError()===gl.NO_ERROR,'Sidebar interaction produced a WebGL error');result.passed=true;
 }catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='sidebar-result';output.textContent=JSON.stringify(result);document.body.append(output);
})();
"""
    anchor = "window.addEventListener('resize',draw);draw();"
    assert page.count(anchor) == 1
    path = tmp_path / "sidebar.html"
    path.write_text(page.replace(anchor, anchor + checks), encoding="utf8")
    result = browser_result(
        browser,
        tmp_path,
        path.read_text(encoding="utf8"),
        "sidebar-result",
        path=path,
        window="1200,900",
        budget_ms=3000,
        timeout=30,
        headless="--headless=new",
    )
    assert result.get("passed"), result
    assert scene == original
