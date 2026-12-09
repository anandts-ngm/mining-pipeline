"""A compact layer tree keeps the full scientific qualifications one click away, offline."""

import copy
import json

import numpy as np

from mining_pipeline.core.datasets.scene_transport import SceneDocument
from mining_pipeline.core.datasets.scientific_scene import compressed_geometry
from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import png_data_uri
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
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
  // The ground image choice waits in its group, which opens closed as every group does.
  const maps=document.getElementById('layers-maps');
  check(!maps.open&&!document.getElementById('drape').checkVisibility(),'The ground image choice is shown before its group is opened');
  maps.querySelector(':scope > summary').click();
  check(document.getElementById('drape').checkVisibility(),'The ground image choice is not shown in its opened group');
  check(hud.scrollWidth<=hud.clientWidth+1,'Long raster option creates horizontal sidebar overflow');
  check(document.getElementById('drape').options[0].textContent===S.surfaces[0].name,'Long raster option name was truncated or rewritten');
  check(!document.getElementById('scene-status-cue'),'A planning exclusion banner is back in the layer list');
  const display=document.getElementById('layers-display');
  check(display?.tagName==='DETAILS'&&!display.open&&display.querySelector('input[data-ov]'),'The licence outlines are not in Display, closed at first');
  const heading=display.querySelector(':scope > summary');heading.focus();check(document.activeElement===heading,'Layer group summary cannot receive keyboard focus');heading.click();check(display.open,'Layer group does not open');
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
  check(overlayVisible[0]&&overlayFeatures.length===1,'Mapped checkbox no longer enables the layer');
  overlay.checked=false;overlay.dispatchEvent(new Event('change'));check(!overlayVisible[0]&&overlayFeatures.length===0,'Mapped checkbox no longer releases the layer');
  const source=document.querySelector('#surface-legend details');check(source&&!source.open,'Full raster qualification is not disclosed');
  source.querySelector('summary').click();check(source.textContent.includes('SWIR-6')&&source.textContent.includes('2.185')&&source.textContent.includes(S.surfaces[0].legend.note),'Band metadata or original legend qualification lost');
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
  const list=id=>{const select=document.getElementById(id);return select&&[select.closest('details.layer-group').id,[...select.options].map(o=>o.textContent)];};
  result.lists={magnetics:list('drape-magnetics'),maps:list('drape'),ip:list('drape-ip')};
  result.shells=[...document.querySelectorAll('#hud input[data-i]')].map(t=>[S.bodies[+t.dataset.i].name,t.closest('details.method-group').id]);
  const magnetic=document.getElementById('drape-magnetics'),maps=document.getElementById('drape');
  const choose=(select,value)=>{select.value=String(value);select.dispatchEvent(new Event('change'));};
  result.opening=[surfaceIndex,maps.value,magnetic.value];
  // One ground image at a time: a magnetic map chosen under Magnetics replaces the base map, and
  // the maps' list says None.
  choose(magnetic,1);result.magnetic=[surfaceIndex,maps.value,magnetic.value];
  // None in a list that does not hold the image shown leaves it shown; in the list holding it,
  // it hides it.
  choose(maps,-1);result.otherNone=[surfaceIndex,maps.value,magnetic.value];
  choose(magnetic,-1);result.ownNone=[surfaceIndex,maps.value,magnetic.value];
  choose(maps,0);result.back=[surfaceIndex,maps.value,magnetic.value];
  // The lists' opacities move together.
  const opacity=document.getElementById('alp-magnetics');opacity.value='0.75';opacity.dispatchEvent(new Event('input'));
  result.opacity=[groundOpacity,document.getElementById('alp').value];
  result.passed=true;
 }catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='geophysics-result';output.textContent=JSON.stringify(result);document.body.append(output);
})();
"""


def test_geophysics_lists_magnetics_and_ip_apart_with_their_own_ground_images(tmp_path):
    """Geophysics heads Magnetics and IP apart: a magnetic shell and the magnetic maps under
    Magnetics, an IP shell under IP; the maps and remote sensing keep the other ground images.
    One ground image shows at a time across the lists, and every group opens closed."""

    browser = require_browser("geophysics lists magnetics and IP apart")
    scene = _scene()
    (ip,) = scene["bodies"]
    scene["bodies"] = [
        ip,
        {**ip, "name": "Test magnetic body", "quantity": "susceptibility", "level": 0.01,
         "unit": "SI", "category": "magnetics"},
    ]  # fmt: skip
    image = png_data_uri(np.zeros((2, 2, 3), dtype=np.uint8))
    scene["surfaces"] = [
        {"name": "Terrain hillshade", "extent": [-100, -100, 100, 100], "image": image,
         "category": "base"},
        {"name": "Reduced to the pole (nT) · walking survey · mag-r1",
         "extent": [-100, -100, 100, 100], "image": image, "category": "magnetics",
         "visible_default": False},
    ]  # fmt: skip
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
        ["Test magnetic body", "layers-magnetics"],
        ["Test IP body", "layers-ip"],
    ]
    assert result["lists"] == {
        "magnetics": ["layers-magnetics", [scene["surfaces"][1]["name"], "None"]],
        "maps": ["layers-maps", ["Terrain hillshade", "None"]],
        "ip": None,
    }
    assert result["opening"] == [0, "0", "-1"]
    assert result["magnetic"] == [1, "-1", "1"]
    assert result["otherNone"] == [1, "-1", "1"]
    assert result["ownNone"] == [-1, "-1", "-1"]
    assert result["back"] == [0, "0", "-1"]
    assert result["opacity"] == [0.75, "0.75"]


HEADINGS_CHECKS = r"""
(() => {
 const result={};
 try{
  // The choices and their headings, not the button that shows the choice where the browser lets
  // the page draw the list.
  const lists=()=>Object.fromEntries([...document.querySelectorAll('select[data-drape]')].map(select=>[select.dataset.drape||'maps',
   [...select.children].filter(child=>child.tagName!=='BUTTON').map(child=>child.tagName==='OPTGROUP'?[child.label,[...child.children].map(o=>o.textContent)]:child.textContent)]));
  result.english=lists();
  // An image's run is in its legend's note, where the list no longer names it.
  const magnetic=document.getElementById('drape-magnetics');magnetic.value='2';magnetic.dispatchEvent(new Event('change'));
  result.legend=[document.getElementById('surface-name').textContent,document.getElementById('surface-legend').textContent];
  SceneI18n.set('mn');result.mongolian=lists().magnetics.map(item=>Array.isArray(item)?item[0]:item);SceneI18n.set('en');
  result.passed=true;
 }catch(error){result.error=String(error&&error.stack||error);}
 const output=document.createElement('pre');output.id='headings-result';output.textContent=JSON.stringify(result);document.body.append(output);
})();
"""


def test_the_magnetic_maps_are_listed_under_their_area_and_survey(tmp_path):
    """Each magnetic map is listed under a heading of its area (Licence-wide where it has none and
    the view has areas) and its survey, every heading once even where its images are not
    neighbours in the scene, so an image is named by its quantity alone; its run is in its
    legend. The other list heads its licence-wide images alike, and the headings are read in
    Mongolian."""

    browser = require_browser("the magnetic maps listed under their area and survey")
    scene = _scene()
    image = png_data_uri(np.zeros((2, 2, 3), dtype=np.uint8))
    extent = [-100, -100, 100, 100]

    def magnetic(name, run, group, area=None):
        return {
            "name": name, "extent": extent, "image": image, "category": "magnetics",
            "visible_default": False, "group": group, "run_id": run,
            **({"area": area} if area else {}),
            "legend": {"note": f"XV_Phase11_grid_v01.tif of run {run}, as the magnetics package draws it."},
        }  # fmt: skip

    scene["surfaces"] = [
        {"name": "Terrain hillshade", "extent": extent, "image": image, "category": "base"},
        magnetic("Reduced to the pole (nT)", "mag-2d", "merged flown and walking field"),
        magnetic("Tilt derivative (degrees)", "mag-south", "walking survey", "South"),
        magnetic("Tilt derivative (degrees)", "mag-2d", "merged flown and walking field"),
    ]
    page = render_scene_html(scene)
    result = browser_result(
        browser,
        tmp_path,
        page.replace(FIRST_DRAW, FIRST_DRAW + HEADINGS_CHECKS),
        "headings-result",
        window="1200,900",
    )
    assert result.get("passed"), result
    assert result["english"] == {
        "magnetics": [
            ["South · walking survey", ["Tilt derivative (degrees)"]],
            [
                "Licence-wide · merged flown and walking field",
                ["Reduced to the pole (nT)", "Tilt derivative (degrees)"],
            ],
            "None",
        ],
        "maps": [["Licence-wide · Base map", ["Terrain hillshade"]], "None"],
    }
    name, legend = result["legend"]
    assert name == "Tilt derivative (degrees)" and "of run mag-south" in legend, result
    assert result["mongolian"] == [
        "South · явган зураглал",
        "Тусгай зөвшөөрлийн хэмжээнд · агаарын ба явган зураглалын нэгтгэсэн орон",
        "Байхгүй",
    ]
