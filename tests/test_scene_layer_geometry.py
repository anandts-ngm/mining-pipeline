"""A layer that opens hidden keeps its geometry beside the page until it is first shown."""

import contextlib
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.datasets.scene_transport import (
    read_scene_payload,
    scene_asset_dependencies,
)
from mining_pipeline.core.datasets.scientific_scene import encode_display_surface
from mining_pipeline.products import scene_assets
from mining_pipeline.products.scene_assets import package_scene_assets, write_scene_document
from mining_pipeline.products.scene_compose import textured_mesh
from mining_pipeline.products.scene_update import rebase_scene_links
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene

SHELL_FIELDS = ["vertices", "faces", "doi_solid", "display_shell"]


def _square(west: float, east: float, z: float = 0.0, half: float = 30.0):
    points = np.array([[west, -half, z], [east, -half, z], [east, half, z], [west, half, z]])
    return points, np.array([[0, 1, 2], [0, 2, 3]])


def _shell(name: str, west: float, east: float, *, visible: bool) -> dict:
    """A judged shell: its surface, its solid inside the DOI and its faint whole."""

    return {
        "name": name,
        "quantity": "chargeability",
        "level": 12.5,
        "unit": "mV/V",
        "colour": [0.9, 0.7, 0.1],
        "parts": [],
        "visible_default": visible,
        **encode_display_surface(*_square(west, east)),
        "doi_solid": encode_display_surface(*_square(west + 10, east - 10)),
        "display_shell": encode_display_surface(*_square(west, east)),
        "inside_doi_fraction": 0.5,
        "inside_doi_basis": "doi_ip_index at most 0.4",
    }


def _section(name: str, northing: float, *, visible: bool) -> dict:
    points = np.array(
        [[-50, northing, 10], [50, northing, 10], [50, northing + 30, 10], [-50, northing + 30, 10]]
    )
    # Each section's own image, so each is a file of its own beside the page.
    low = 20 if visible else 90
    rgba = np.array([[[240, low, low, 255], [low, low, 240, 255]]], dtype=np.uint8)
    return textured_mesh(
        name,
        f"IP sections: {name}",
        points,
        [[0, 1, 2], [0, 2, 3]],
        [[0, 0], [1, 0], [1, 1], [0, 1]],
        rgba,
        legend={"colours": ["#f01414", "#1414f0"]},
        visible=visible,
    )


def _layers() -> dict:
    """A view of a shell and a section shown when the page opens, and one of each hidden."""

    scene = _scene()
    scene["drillholes"] = []
    scene["geology"] = []
    scene["bodies"] = [
        _shell("Shown shell", -90.0, -30.0, visible=True),
        {**_shell("Hidden shell", 30.0, 90.0, visible=False), "display_cell_m": 1.0},
    ]
    scene["textured"] = [
        _section("chargeability", -95.0, visible=True),
        _section("resistivity", 60.0, visible=False),
    ]
    return scene


def test_a_hidden_layer_keeps_its_geometry_beside_the_page_and_reads_back_whole(tmp_path):
    scene = _layers()
    original = copy.deepcopy(scene)
    path = tmp_path / "view" / "scene.html"
    path.parent.mkdir()
    write_scene_document(path, scene, asset_threshold_bytes=0)
    transported = read_scene_payload(path, hydrate=False)
    shown, hidden = transported["bodies"]
    # A layer that opens shown is drawn from the page itself.
    assert "geometry" not in shown and {"vertices", "faces", "doi_solid"} <= set(shown)
    # One that opens hidden names the file holding its geometry and the fields it holds.
    assert not set(SHELL_FIELDS) & set(hidden)
    reference = hidden["geometry"]["scene_asset"]
    assert reference["kind"] == "layer_geometry" and reference["fields"] == SHELL_FIELDS
    assert reference["path"].startswith("Scene_Assets/")
    # Its details stay on the page: the share inside the DOI, its basis and its parts.
    assert hidden["inside_doi_basis"] == "doi_ip_index at most 0.4" and hidden["parts"] == []
    section_shown, section_hidden = transported["textured"]
    assert "geometry" not in section_shown and "uv" in section_shown
    assert section_hidden["geometry"]["scene_asset"]["fields"] == ["vertices", "faces", "uv"]
    assert not {"vertices", "faces", "uv"} & set(section_hidden)
    # Every view reading the page (the OMF writer, the drill logs, the native viewer) reads the
    # geometry back as it was written.
    assert read_scene_payload(path) == original
    assert scene == original
    # Publishing takes the geometry files with the images: two shells' and sections' files,
    # and the two section images.
    dependencies = scene_asset_dependencies(transported, path.parent)
    assert len(dependencies) == 4
    assert all(dependency.parent == path.parent / "Scene_Assets" for dependency in dependencies)
    # Written beside another folder, the references are copied with their declared fields and
    # rebased links still name the same files.
    other = tmp_path / "other" / "scene.html"
    other.parent.mkdir()
    copied = package_scene_assets(transported, other, source_parent=path.parent)
    assert copied["bodies"][1]["geometry"] == hidden["geometry"]
    assert (other.parent / reference["path"]).read_bytes() == (
        path.parent / reference["path"]
    ).read_bytes()
    rebased = rebase_scene_links(transported, path.parent, tmp_path / "elsewhere")
    assert rebased["bodies"][1]["geometry"]["scene_asset"]["path"] == (
        "../view/" + reference["path"]
    )


def test_a_small_view_stays_one_self_contained_page(tmp_path):
    path = tmp_path / "scene.html"
    write_scene_document(path, _layers())
    transported = read_scene_payload(path, hydrate=False)
    assert not (tmp_path / "Scene_Assets").exists()
    assert all("geometry" not in record for record in transported["bodies"])


def test_geometry_too_large_for_one_file_stays_on_the_page(tmp_path, monkeypatch):
    scene = _layers()
    hidden = json.dumps(
        {key: scene["bodies"][1][key] for key in SHELL_FIELDS}, separators=(",", ":")
    )
    monkeypatch.setattr(scene_assets, "MAX_SCENE_ASSET_PAYLOAD_BYTES", len(hidden) - 1)
    path = tmp_path / "scene.html"
    write_scene_document(path, scene, asset_threshold_bytes=0)
    transported = read_scene_payload(path, hydrate=False)
    # Never simplified to fit: the shell is drawn from the page, where the page's budget decides.
    assert "geometry" not in transported["bodies"][1]
    assert transported["bodies"][1]["display_shell"] == scene["bodies"][1]["display_shell"]
    # The section's geometry, smaller than the bound, still goes beside the page.
    assert "geometry" in transported["textured"][1]


def _packed(tmp_path):
    path = tmp_path / "scene.html"
    write_scene_document(path, _layers(), asset_threshold_bytes=0)
    transported = read_scene_payload(path, hydrate=False)
    return path, transported, transported["bodies"][1]["geometry"]["scene_asset"]


def _rewrite(path, transported):
    from mining_pipeline.products.scene_browser import render_scene_html

    path.write_text(render_scene_html(transported), encoding="utf8")


def test_geometry_that_differs_from_its_reference_is_refused(tmp_path):
    path, transported, reference = _packed(tmp_path)
    asset = path.parent / reference["path"]
    content = asset.read_bytes()
    # A file whose bytes changed.
    asset.write_bytes(content.replace(b"faces", b"facez", 1))
    with pytest.raises(ValueError, match="hash"):
        read_scene_payload(path)
    asset.write_bytes(content)
    # A reference naming fields its file does not hold, or none at all.
    for fields in (["vertices", "faces"], None, ["vertices", "vertices"], ["colour"]):
        changed = copy.deepcopy(transported)
        declared = changed["bodies"][1]["geometry"]["scene_asset"]
        if fields is None:
            del declared["fields"]
        else:
            declared["fields"] = fields
        _rewrite(path, changed)
        with pytest.raises(ValueError, match="fields"):
            read_scene_payload(path)
    # A record holding inline a field its file holds too.
    changed = copy.deepcopy(transported)
    changed["bodies"][1]["faces"] = transported["bodies"][0]["faces"]
    _rewrite(path, changed)
    with pytest.raises(ValueError, match="repeats"):
        read_scene_payload(path)
    # A section's geometry under a shell, whose fields a shell does not hold.
    changed = copy.deepcopy(transported)
    changed["bodies"][1]["geometry"] = transported["textured"][1]["geometry"]
    _rewrite(path, changed)
    with pytest.raises(ValueError, match="fields"):
        read_scene_payload(path)


_PROBE = r"""
<script>
window.layerProbe={scripts:[],paused:new Set(),held:[],errors:[]};
window.addEventListener('error',event=>layerProbe.errors.push(String(event.message)));
window.addEventListener('unhandledrejection',event=>layerProbe.errors.push(String(event.reason)));
const appendScript=Node.prototype.appendChild;
Node.prototype.appendChild=function(child){if(child.tagName==='SCRIPT'&&child.src){layerProbe.scripts.push(child.src);
 if(layerProbe.paused.has(child.src)){layerProbe.held.push([this,child]);return child;}}return appendScript.call(this,child);};
layerProbe.release=source=>{layerProbe.paused.delete(source);for(const [parent,script] of layerProbe.held.splice(0))appendScript.call(parent,script);};
</script>
"""

_CHECKS = r"""
(() => {
const expect=(condition,message)=>{if(!condition)throw Error(message);};
const wait=async(predicate,message)=>{for(let i=0;i<250;i++){if(predicate())return;await new Promise(resolve=>setTimeout(resolve,20));}throw Error('Timed out: '+message);};
const assetURL=reference=>new URL(reference.scene_asset.path,document.baseURI).href;
const requests=url=>layerProbe.scripts.filter(source=>source===url).length;
const status=()=>document.getElementById('layer-status').textContent;
const tick=(box,on)=>{box.checked=on;box.dispatchEvent(new Event('change'));};
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={protocol:location.protocol};
 try{
  const hidden=1,shellURL=assetURL(S.bodies[hidden].geometry),sectionURL=assetURL(S.textured[1].geometry);
  // The tree is rebuilt when the language changes, so its ticks are found afresh each time.
  const shellBox=()=>document.querySelector(`input[data-i="${hidden}"]`);
  const sectionBox=()=>[...document.querySelectorAll('input[data-tx]')].find(box=>box.dataset.tx===textured[1].toggle);
  // The page opens with its shown layers drawn from itself and nothing asked for the others.
  // Under three.js the engine reads the layers and the page holds no buffers of its own.
  const own=engineName!=='three',context=own?gl:canvas.getContext('webgl2');
  expect(meshes[0].geometry==='ready'&&(own?meshes[0].count>0&&textured[0].count>0:three.state('body:0')==='ready'&&three.state('textured:0')==='ready'),'a shown layer is not drawn from the page');
  expect(meshes[hidden].count===0&&meshes[hidden].geometry==='idle','the hidden shell has geometry at opening');
  expect(textured[1].count===0&&textured[1].geometry==='idle','the hidden section has geometry at opening');
  expect(requests(shellURL)===0&&requests(sectionURL)===0,'a hidden layer was asked for at opening');
  expect(!document.getElementById('beyond'),'a switch draws shells beyond the depth of investigation');
  expect(status()==='','the status speaks at opening');
  __SCENARIO__
  expect(context.getError()===context.NO_ERROR,'a WebGL error');
  expect(layerProbe.errors.length===0,'script errors: '+layerProbe.errors.join('; '));
  result.passed=true;
 }catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='layer-result';output.textContent=JSON.stringify(result);document.body.append(output);
},100));
})();
"""

_LOADS = r"""
  // While its file is on its way the page says so, in the page's language.
  layerProbe.paused.add(shellURL);tick(shellBox(),true);
  expect(meshes[hidden].geometry==='loading','ticking the shell did not ask for it');
  result.loading=status();SceneI18n.set('mn');result.loading_mn=status();SceneI18n.set('en');
  layerProbe.release(shellURL);await wait(()=>meshes[hidden].geometry==='ready','the hidden shell');
  if(own){
   expect(meshes[hidden].count>0&&meshes[hidden].bounds&&meshes[hidden].judged,'the loaded shell has no buffers');
   // Hide pieces is on at opening, so a shell loaded later is drawn through it at once.
   expect(hideSmallPieces&&meshes[hidden].large&&meshes[hidden].ib===meshes[hidden].large.ib,'the loaded shell is not drawn as Hide pieces says');
  }else expect(three.state('body:1')==='ready'&&meshes[hidden].bounds,'three.js has not drawn the loaded shell');
  expect(status()==='','the status stays after loading');
  draw();const at=project(60,0,0);result.picked=inspector.pick(at.x,at.y)?.key;
  // Loaded once, it stays: hiding and showing it again asks for nothing.
  tick(shellBox(),false);tick(shellBox(),true);
  // A hidden section takes its geometry and its image when its group is ticked.
  tick(sectionBox(),true);await wait(()=>textured[1].geometry==='ready'&&(own?textured[1].tex:three.pending()===0),'the hidden section');
  expect(own?textured[1].count>0:three.state('textured:1')==='ready','the loaded section has no buffers');
  result.requests=[requests(shellURL),requests(sectionURL)];
"""

_REFUSED = r"""
  // A file that does not match its reference is refused, said so, and asked for again once the
  // shell is switched off and on.
  tick(shellBox(),true);await wait(()=>meshes[hidden].geometry==='error','the refused shell');
  expect(meshes[hidden].count===0,'a refused shell has buffers');
  result.refused=status();SceneI18n.set('mn');result.refused_mn=status();SceneI18n.set('en');
  tick(shellBox(),false);expect(meshes[hidden].geometry==='idle'&&status()==='','switching it off keeps the refusal');
  tick(shellBox(),true);await wait(()=>meshes[hidden].geometry==='error','the shell asked for again');
  result.requests=requests(shellURL);
"""


@contextlib.contextmanager
def _served(folder: Path) -> Iterator[str]:
    """The address of ``folder`` served on this machine, as the office web server serves a view.

    The suite keeps sockets out of its own process, so the server runs in a process of its own,
    on the loopback address only."""

    process = subprocess.Popen(
        [sys.executable, "-u", "-m", "http.server", "0", "--bind", "127.0.0.1"],
        cwd=folder,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        assert process.stdout is not None
        port = re.search(r"port (\d+)", process.stdout.readline())
        assert port, "the local web server did not start"
        yield f"http://127.0.0.1:{port.group(1)}"
    finally:
        process.terminate()
        process.wait(timeout=10)


def _open(
    tmp_path, scenario: str, *, tamper: bool = False, served: bool = False, engine: str = "webgl"
):
    browser = require_browser("loading a hidden layer's geometry when it is first shown")
    query = "?engine=three" if engine == "three" else ""
    path = tmp_path / "view.html"
    write_scene_document(path, _layers(), asset_threshold_bytes=0)
    if tamper:
        reference = read_scene_payload(path, hydrate=False)["bodies"][1]["geometry"]
        asset = path.parent / reference["scene_asset"]["path"]
        asset.write_bytes(asset.read_bytes().replace(b"faces", b"facez", 1))
    page = path.read_text(encoding="utf8")
    page = page.replace('<script id="scene"', _PROBE + '<script id="scene"', 1)
    page = before_first_draw(page, _CHECKS.replace("__SCENARIO__", scenario))
    if not served:
        return browser_result(
            browser,
            tmp_path,
            page,
            "layer-result",
            path=path,
            window="900,700",
            budget_ms=15000,
            url=path.as_uri() + query,
        )
    with _served(tmp_path) as address:
        return browser_result(
            browser,
            tmp_path,
            page,
            "layer-result",
            path=path,
            window="900,700",
            budget_ms=15000,
            url=f"{address}/{path.name}{query}",
        )


LOADED = {
    "passed": True,
    "loading": "Loading the layers switched on…",
    "loading_mn": "Асаасан давхаргуудыг ачаалж байна…",
    "picked": "body:1",
    "requests": [1, 1],
}


@pytest.mark.parametrize("engine", ["webgl", "three"])
def test_a_hidden_layer_is_loaded_the_first_time_it_is_shown_from_disk(tmp_path, engine):
    assert _open(tmp_path, _LOADS, engine=engine) == {"protocol": "file:", **LOADED}


@pytest.mark.parametrize("engine", ["webgl", "three"])
def test_a_hidden_layer_is_loaded_the_first_time_it_is_shown_from_a_web_server(tmp_path, engine):
    assert _open(tmp_path, _LOADS, served=True, engine=engine) == {"protocol": "http:", **LOADED}


@pytest.mark.parametrize("engine", ["webgl", "three"])
def test_a_hidden_layers_file_that_does_not_match_is_refused_and_tried_again(tmp_path, engine):
    """Under three.js as under the page's own WebGL, the status line at the tree's foot says
    while a layer switched on is loading and when it could not be loaded or verified."""

    assert _open(tmp_path, _REFUSED, tamper=True, engine=engine) == {
        "protocol": "file:",
        "passed": True,
        "refused": "A layer switched on could not be loaded or verified. Switch it off and on to "
        "retry.",
        "refused_mn": "Асаасан давхаргыг ачаалж эсвэл шалгаж чадсангүй. Дахин оролдохын тулд "
        "унтрааж асаана уу.",
        "requests": 2,
    }


def test_the_asset_files_are_named_by_their_content(tmp_path):
    path, _transported, reference = _packed(tmp_path)
    asset = path.parent / reference["path"]
    assert asset.name == f"{hashlib.sha256(asset.read_bytes()).hexdigest()}.js"
    assert reference["sha256"] == asset.name.removesuffix(".js")
