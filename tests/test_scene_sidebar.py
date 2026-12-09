"""A compact layer tree keeps the full scientific qualifications one click away, offline."""

import copy
import json

from mining_pipeline.core.datasets.scene_transport import SceneDocument
from mining_pipeline.core.datasets.scientific_scene import (
    compressed_geometry,
    encode_display_surface,
)
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene, cube
from tests.test_scene_isolation import cube_cells


def _cell_scene() -> dict:
    """The shared fixture with its shell drawn from its cells."""

    scene = _scene()
    body = {key: value for key, value in scene["bodies"][0].items() if key not in ("vertices", "faces")}  # fmt: skip
    scene["bodies"] = [{**body, "cell_mask": cube_cells((0.0, 0.0, -40.0), 20.0)}]
    return scene


def test_sidebar_keeps_exact_notes_behind_about_and_layers_in_compact_groups(tmp_path):
    browser = require_browser("sidebar keeps exact notes behind About and layers in compact groups")
    scene = _cell_scene()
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
    assert json.loads(document.scene_json) == compressed_geometry(original)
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
  // The view lays no image on its ground (the owner's decision of 9 December 2026): no list
  // chooses one.
  check(!document.getElementById('drape')&&!document.getElementById('layers-maps'),'A ground image choice is back in the layer list');
  check(!document.getElementById('scene-status-cue'),'A planning exclusion banner is back in the layer list');
  const display=document.getElementById('layers-display');
  check(display?.tagName==='DETAILS'&&!display.open&&display.querySelector('input[data-ov]'),'The licence outlines are not in Display, closed at first');
  const heading=display.querySelector(':scope > summary');heading.focus();check(document.activeElement===heading,'Layer group summary cannot receive keyboard focus');heading.click();check(display.open,'Layer group does not open');
  check(hud.scrollWidth<=hud.clientWidth+1,'Opening layer controls creates horizontal sidebar overflow');
  const body=document.querySelector('input[data-i="0"]');
  // A shell excluded from planning opens shown, as everything does (the owner's decision of 9 December 2026).
  check(visible[0]&&body.checked,'A diagnostic shell opens hidden');
  check(!body.closest('label').textContent.includes('Excluded'),'The layer list repeats the planning exclusion');
  check(body.closest('label').textContent.includes('top 30 m below ground'),'Body depth lost its vertical reference');
  check(body.closest('label').textContent.includes('within DOI 25%'),'Body support fraction lost its DOI basis');
  body.checked=false;body.dispatchEvent(new Event('change'));check(!visible[0],'Body checkbox no longer hides the body');
  body.checked=true;body.dispatchEvent(new Event('change'));check(visible[0],'Body checkbox no longer enables the body');
  inspector.inspect('body:0');check(!panel.hidden&&panel.textContent.includes('Excluded from planning'),'The details lost the planning exclusion');
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));check(panel.hidden,'Closing the details leaves an empty panel open');
  body.checked=false;body.dispatchEvent(new Event('change'));check(!visible[0],'Body checkbox no longer changes visibility');
  const overlay=document.querySelector('input[data-ov="0"]');overlay.checked=true;overlay.dispatchEvent(new Event('change'));
  check(overlayVisible[0]&&overlayFeatures.length===1,'Mapped checkbox no longer enables the layer');
  overlay.checked=false;overlay.dispatchEvent(new Event('change'));check(!overlayVisible[0]&&overlayFeatures.length===0,'Mapped checkbox no longer releases the layer');
  document.getElementById('about-open').click();check(about.open&&notes[0].checkVisibility(),'Scientific notes cannot be opened');
  document.getElementById('about-close').click();check(!about.open,'Scientific notes cannot be closed again');
  inspector.inspect('hole:0');const feature=document.getElementById('feature-inspector');
  check(!feature.hidden,'Feature inspector no longer opens');
  check(JSON.stringify(S)===original,'Sidebar interaction mutated the scientific scene');
  check(canvas.getContext('webgl2').getError()===0,'Sidebar interaction produced a WebGL error');result.passed=true;
 }catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='sidebar-result';output.textContent=JSON.stringify(result);document.body.append(output);
})();
"""
    anchor = FIRST_DRAW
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
    )
    assert result.get("passed"), result
    assert scene == original


GEOPHYSICS_CHECKS = r"""
(() => {
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 try{
  const opened=[...document.querySelectorAll('#hud details')].filter(d=>d.open).map(d=>d.id||d.className);
  check(!opened.length,'a group opens open: '+opened);
  check(panels.open==='layers'&&document.getElementById('legend').hidden,'the legend opens open');
  check(document.getElementById('minimap').hidden,'the overview map opens open');
  result.methods=[...document.querySelectorAll('#layers-geophysics details.method-group')].map(d=>[d.id,d.querySelector(':scope>summary').textContent]);
  result.shells=[...document.querySelectorAll('#hud input[data-i]')].map(t=>[S.bodies[+t.dataset.i].name,t.closest('details.method-group').id,t.checked]);
  // A shell's certain core and widest extent are rows of their own right under it, their
  // swatches as faint as they are drawn.
  const shell=document.querySelector('#hud input[data-i="0"]').closest('.layer-row');
  const after=[];for(let row=shell.nextElementSibling;row&&row.matches('.layer-row');row=row.nextElementSibling)after.push(row);
  result.certainty=after.map(row=>{const tick=row.querySelector('input[data-i]');return [+tick.dataset.i,row.querySelector('label').textContent.trim(),tick.checked,row.querySelector('.sw').style.opacity];});
  result.selector=!!document.querySelector('#hud select[data-certainty],#certainty-extent');
  // A certainty row is a layer like any other: its tick hides it alone.
  const core=document.querySelector('#hud input[data-i="2"]');core.click();result.coreOff=S.bodies.map((_,i)=>!!visible[i]);
  result.passed=true;
 }catch(error){result.error=String(error&&error.stack||error);}
 const output=document.createElement('pre');output.id='geophysics-result';output.textContent=JSON.stringify(result);document.body.append(output);
})();
"""


def test_geophysics_lists_magnetics_and_ip_apart_and_each_shell_s_certainty_under_it(tmp_path):
    """Geophysics heads Magnetics and IP apart: a magnetic shell under Magnetics, an IP shell under
    IP, every group closed at opening. A shell's certain core and widest extent are ordinary
    layers listed right under it, shown when the page opens with their swatches at the
    ensemble's opacity, each hidden by its own tick; no list chooses how certain the bodies
    drawn are (the owner's decision of 9 December 2026)."""

    browser = require_browser("geophysics lists magnetics and IP apart")
    scene = _cell_scene()
    (ip,) = scene["bodies"]
    magnetic = {**ip, "name": "Test magnetic body", "quantity": "susceptibility", "level": 0.01,
                "unit": "SI", "category": "magnetics", "node_id": "shell:magnetic",
                "colour": [0.85, 0.13, 0.13]}  # fmt: skip
    certainty = {key: value for key, value in magnetic.items() if key != "node_id"}
    scene["bodies"] = [
        magnetic,
        ip,
        {**certainty, "name": "Certain core", "certainty": "core", "certainty_of": "shell:magnetic",
         "cell_mask": cube_cells((0.0, 0.0, -40.0), 10.0)},
        {**certainty, "name": "Widest extent", "certainty": "widest",
         "certainty_of": "shell:magnetic", "cell_mask": cube_cells((0.0, 0.0, -40.0), 30.0)},
    ]  # fmt: skip
    scene["faint"] = {"beyond_doi": 0.3, "ensemble": 0.35}
    page = render_scene_html(scene)
    assert page.count(FIRST_DRAW) == 1
    result = browser_result(
        browser,
        tmp_path,
        page.replace(FIRST_DRAW, FIRST_DRAW + GEOPHYSICS_CHECKS),
        "geophysics-result",
        window="1200,900",
    )
    assert result.get("passed"), result
    assert result["methods"] == [["layers-magnetics", "Magnetics"], ["layers-ip", "IP"]]
    # A shell that records no category goes with the survey its quantity was inverted from.
    assert result["shells"] == [
        ["Test magnetic body", "layers-magnetics", True],
        ["Certain core", "layers-magnetics", True],
        ["Widest extent", "layers-magnetics", True],
        ["Test IP body", "layers-ip", True],
    ]
    assert result["certainty"] == [
        [2, "Its certain core: every member draws it", True, "0.35"],
        [3, "Its widest extent: any member draws it", True, "0.35"],
    ]
    assert result["selector"] is False
    assert result["coreOff"] == [True, True, False, True]


GEOLOGY_CHECKS = r"""
(() => {
 const result={};
 try{
  const group=document.getElementById('layers-geology');
  const heading=details=>details.querySelector(':scope>summary .title').textContent;
  const read=()=>[...group.querySelectorAll(':scope>details.method-group')].map(d=>[heading(d),
   [...d.querySelectorAll('input[data-ov],input[data-g]')].map(t=>[t.closest('label').textContent.trim(),t.checked])]);
  result.top=!!group&&!group.parentElement.closest('details');
  result.english=read();
  result.swatches=[...group.querySelectorAll('input[data-ov]')].map(t=>t.closest('label').querySelectorAll('.sw').length);
  // The tree is written again in the reader's language.
  SceneI18n.set('mn');const again=document.getElementById('layers-geology');
  result.mongolian=[heading(again),...[...again.querySelectorAll(':scope>details.method-group')].map(heading)];SceneI18n.set('en');
  result.passed=true;
 }catch(error){result.error=String(error&&error.stack||error);}
 const output=document.createElement('pre');output.id='geology-result';output.textContent=JSON.stringify(result);document.body.append(output);
})();
"""


def _geology_layer(name, group, key, label, colour, *, fill=False):
    ring = [[-60.0, -60.0], [60.0, -60.0], [60.0, 60.0], [-60.0, 60.0], [-60.0, -60.0]]
    return {
        "name": name, "title": name, "category": "geology", "geology_group": group,
        "label_role": "feature", **({"fill": True} if fill else {}),
        "classes": [{"key": key, "label": label, "colour": colour, "count": 1}],
        "rings": [{"pts": ring if fill else ring[:2], "cls": key}], "visible_default": True,
    }  # fmt: skip


def test_geology_is_one_group_of_the_mapped_geology_in_a_map_legend_s_order(tmp_path):
    """The mapped geology is a top-level group, Geology, of five groups in the order of a
    geological map's legend whatever the order of the layers in the scene: Lithology,
    Structural geology, Hydrothermal alteration, Mineralization and Structural controls, each
    layer shown at opening with its classes' swatches; the modelled fault surfaces of the drill
    runs are listed under Structural geology. The headings are read in Mongolian."""

    browser = require_browser("the geology group")
    scene = _cell_scene()
    scene["overlays"] = [
        _geology_layer("Fault intersection", "Structural controls", "x", "Fault intersection", [0.9, 0.1, 0.6]),
        _geology_layer("Silicification", "Hydrothermal alteration", "si", "Silicification", [0.95, 0.9, 0.2], fill=True),
        _geology_layer("Fault", "Structural geology", "f", "Fault", [0.8, 0.1, 0.1]),
        _geology_layer("Geological map", "Lithology", "gr", "Granite", [0.9, 0.5, 0.5], fill=True),
        _geology_layer("Mineral occurrence", "Mineralization", "occ", "Mineral occurrence", [0.6, 0.1, 0.7], fill=True),
    ]  # fmt: skip
    scene["geology"] = [
        {"name": "Fault F1", "colour": [0.5, 0.5, 0.5], "visible_default": False,
         **encode_display_surface(*cube((0.0, 0.0, -40.0), 30.0))},
    ]  # fmt: skip
    page = render_scene_html(scene)
    result = browser_result(
        browser,
        tmp_path,
        page.replace(FIRST_DRAW, FIRST_DRAW + GEOLOGY_CHECKS),
        "geology-result",
        window="1200,900",
    )
    assert result.get("passed"), result
    assert result["top"] is True, result
    assert result["english"] == [
        ["Lithology", [["Geological map", True]]],
        ["Structural geology", [["Fault", True], ["Fault F1", False]]],
        ["Hydrothermal alteration", [["Silicification", True]]],
        ["Mineralization", [["Mineral occurrence", True]]],
        ["Structural controls", [["Fault intersection", True]]],
    ]
    assert result["swatches"] == [1, 1, 1, 1, 1]
    assert result["mongolian"] == [
        "Геологи",
        "Чулуулгийн төрөл",
        "Структур геологи",
        "Гидротермаль хувирал",
        "Хүдэржилт",
        "Хүдэржилтийг хянагч структур",
    ]
