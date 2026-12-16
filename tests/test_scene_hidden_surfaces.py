"""A body or shell that opens hidden keeps the points and triangles of its surface beside the
page until the reader first shows it, however small the view: its cells and the rest of its
surface's record stay on the page, every reader of the page reads it back whole, and the page
draws it from the file to the same pixels as from the page itself."""

from __future__ import annotations

import copy
import json

import pytest

from mining_pipeline.core.datasets.scene_transport import (
    read_scene_payload,
    scene_asset_dependencies,
)
from mining_pipeline.core.datasets.scientific_scene import compressed_geometry
from mining_pipeline.engine.publication import headless
from mining_pipeline.engine.publication.web_site import view_files
from mining_pipeline.products.scene_assets import package_scene_assets, write_scene_document
from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import before_first_draw, browser_result, require_browser
from tests.helpers.scenes import _scene, rebased_links
from tests.test_scene_body_surfaces import drawn_surface
from tests.test_scene_layer_geometry import _PROBE, _shell

PARTS = ["surface.inside", "surface.beyond"]


def _view() -> dict:
    """A shell shown at opening and one hidden, each drawn as its surface, half of each beyond
    its depth of investigation."""

    scene = _scene()
    scene["drillholes"], scene["geology"], scene["textured"] = [], [], []
    scene["bodies"] = [
        _shell("Shown shell", -90.0, visible=True),
        _shell("Hidden shell", 30.0, visible=False),
    ]
    for body in scene["bodies"]:
        body["surface"] = drawn_surface(body["cell_mask"])
    return scene


def _written(tmp_path):
    path = tmp_path / "view" / "scene.html"
    path.parent.mkdir()
    write_scene_document(path, _view())
    return path, read_scene_payload(path, hydrate=False)


def test_a_hidden_surface_waits_beside_the_page_and_reads_back_whole(tmp_path):
    scene = _view()
    original = copy.deepcopy(scene)
    path, transported = _written(tmp_path)
    shown, hidden = transported["bodies"]
    page = compressed_geometry(original)["bodies"]
    # The shown shell is drawn from the page; both keep their cells there.
    assert shown == page[0]
    assert hidden["cell_mask"] == page[1]["cell_mask"]
    # The hidden shell's file holds each part's points and triangles; the rest of each part
    # (its encoding, counts, identity and triangles per piece) stays on its record.
    reference = hidden["geometry"]["scene_asset"]
    assert reference["kind"] == "layer_geometry" and reference["fields"] == PARTS
    for name in ("inside", "beyond"):
        whole = page[1]["surface"][name]
        assert hidden["surface"][name] == {
            key: value for key, value in whole.items() if key not in ("vertices", "faces")
        }
    # Read back, the scene is the one written, field for field and in the writer's order.
    restored = read_scene_payload(path)
    assert json.dumps(restored) == json.dumps(compressed_geometry(original))
    assert scene == original
    # A site publish and a deliverables record take the file with the page.
    files = scene_asset_dependencies(transported, path.parent)
    assert files == [path.parent / reference["path"]]
    assert path.parent / reference["path"] in view_files(path)
    # Written beside another folder, the reference is copied with its file.
    other = tmp_path / "other" / "scene.html"
    other.parent.mkdir()
    copied = package_scene_assets(transported, other, source_parent=path.parent)
    assert copied["bodies"][1]["geometry"] == hidden["geometry"]
    assert (other.parent / reference["path"]).read_bytes() == files[0].read_bytes()
    rebased = rebased_links(transported, path.parent, tmp_path / "elsewhere")
    assert rebased["bodies"][1]["geometry"]["scene_asset"]["path"] == "../view/" + reference["path"]


def test_a_view_written_with_its_hidden_surfaces_on_the_page_still_reads(tmp_path):
    """A view written before hidden surfaces waited beside the page holds them inline; it reads
    as it did."""

    scene = compressed_geometry(_view())
    path = tmp_path / "scene.html"
    path.write_text(render_scene_html(scene), encoding="utf8")
    assert read_scene_payload(path) == scene


def _rewrite(path, transported):
    path.write_text(render_scene_html(transported), encoding="utf8")


def test_a_hidden_surface_that_differs_from_its_reference_is_refused(tmp_path):
    path, transported = _written(tmp_path)
    asset = path.parent / transported["bodies"][1]["geometry"]["scene_asset"]["path"]
    content = asset.read_bytes()
    asset.write_bytes(content.replace(b"vertices", b"verticez", 1))
    with pytest.raises(ValueError, match="hash"):
        read_scene_payload(path)
    asset.write_bytes(content)
    cases = [
        # A reference naming a part its file does not hold.
        ("fields", lambda body: body["geometry"]["scene_asset"].update(fields=["surface.inside"])),
        # A part its record has lost.
        ("part on the record", lambda body: body["surface"].pop("beyond")),
        # A part whose record holds its arrays too.
        (
            "part on the record",
            lambda body: body["surface"]["inside"].update(
                vertices=transported["bodies"][0]["surface"]["inside"]["vertices"]
            ),
        ),
    ]
    for message, change in cases:
        changed = copy.deepcopy(transported)
        change(changed["bodies"][1])
        _rewrite(path, changed)
        with pytest.raises(ValueError, match=message):
            read_scene_payload(path)


_CHECKS = r"""
(() => {
const expect=(condition,message)=>{if(!condition)throw Error(message);};
const wait=async(predicate,message)=>{for(let i=0;i<250;i++){if(predicate())return;await new Promise(resolve=>setTimeout(resolve,20));}throw Error('Timed out: '+message);};
const requests=url=>layerProbe.scripts.filter(source=>source===url).length;
const status=()=>document.getElementById('layer-status').textContent;
const box=()=>document.querySelector('#hud input[data-i="1"]');
const show=on=>{if(box().checked!==on)box().click();};
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={protocol:location.protocol};
 try{
  const context=canvas.getContext('webgl2');
  const pixels=()=>{draw();const data=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,data);
   let h=0;for(let i=0;i<data.length;i++)h=(h*31+data[i])|0;return h;};
  const bodyURL=S.bodies[1].geometry?new URL(S.bodies[1].geometry.scene_asset.path,document.baseURI).href:null;
  await wait(()=>three.state('body:0')==='ready','the shell shown at opening');
  expect(three.state('body:1')==='idle','the hidden shell drawn at opening');
  __SCENARIO__
  result.pixels=pixels();
  result.status=status();
  expect(context.getError()===context.NO_ERROR,'a WebGL error');
  expect(layerProbe.errors.length===0,'script errors: '+layerProbe.errors.join('; '));
  result.passed=true;
 }catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='surface-result';output.textContent=JSON.stringify(result);document.body.append(output);
},100));
})();
"""

_INLINE = r"""
  show(true);await wait(()=>three.state('body:1')==='ready'&&three.pending()===0,'the shell shown');
"""

_FILED = r"""
  expect(requests(bodyURL)===0,'the hidden surface was asked for at opening');
  // Hidden again while its file is on its way: it arrives and is not drawn.
  layerProbe.paused.add(bodyURL);show(true);draw();
  expect(three.state('body:1')==='loading','showing the shell did not ask for its surface');
  result.loading=status();
  show(false);layerProbe.release(bodyURL);
  await wait(()=>three.stats().bodies.join()==='1,1','the surface arriving for a hidden shell');
  // Shown, it is drawn from the file it read, which it asks for no more.
  show(true);await wait(()=>three.state('body:1')==='ready'&&three.pending()===0,'the shell shown');
  show(false);show(true);draw();
  result.requests=requests(bodyURL);
"""

_REFUSED = r"""
  // The page reads the engine's states as it draws, a frame after the file is refused.
  show(true);await wait(()=>meshes[1].geometry==='error','the refused surface');
  result.refused=status();
  // Switched off and on, it is asked for again.
  show(false);show(true);await wait(()=>three.state('body:1')==='loading'||meshes[1].geometry==='error','the surface asked for again');
  await wait(()=>meshes[1].geometry==='error','the surface refused again');
  result.requests=requests(bodyURL);show(false);
"""


def _open(tmp_path, scenario: str, *, filed: bool = True, tamper: bool = False, served=False):
    browser = require_browser("loading a hidden shell's surface when it is first shown")
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "view.html"
    if filed:
        write_scene_document(path, _view())
    else:
        path.write_text(render_scene_html(compressed_geometry(_view())), encoding="utf8")
    if tamper:
        reference = read_scene_payload(path, hydrate=False)["bodies"][1]["geometry"]
        asset = path.parent / reference["scene_asset"]["path"]
        asset.write_bytes(asset.read_bytes().replace(b"vertices", b"verticez", 1))
    page = path.read_text(encoding="utf8").replace(
        '<script id="scene"', _PROBE + '<script id="scene"', 1
    )
    page = before_first_draw(page, _CHECKS.replace("__SCENARIO__", scenario))

    def opened(url: str) -> dict:
        return browser_result(
            browser,
            tmp_path,
            page,
            "surface-result",
            path=path,
            window="900,700",
            budget_ms=15000,
            url=url,
        )

    if not served:
        return opened(path.as_uri())
    with headless.served(tmp_path) as address:
        return opened(f"{address}/{path.name}")


def test_a_hidden_shell_is_drawn_from_its_file_as_from_the_page(tmp_path):
    inline = _open(tmp_path / "inline", _INLINE, filed=False)
    # From a folder named in Mongolian, as a licence's folder may be.
    from_disk = _open(tmp_path / "Нэргүй өндөр", _FILED)
    served = _open(tmp_path / "served", _FILED, served=True)
    assert all(result.get("passed") for result in (inline, from_disk, served)), (
        inline,
        from_disk,
        served,
    )
    assert from_disk["protocol"] == "file:" and served["protocol"] == "http:"
    for result in (from_disk, served):
        assert result["loading"] == "Loading the layers switched on…", result
        assert result["requests"] == 1 and result["status"] == "", result
        assert result["pixels"] == inline["pixels"], (result, inline)


def test_a_hidden_shells_file_that_does_not_match_is_refused_and_tried_again(tmp_path):
    result = _open(tmp_path, _REFUSED, tamper=True)
    assert result["passed"], result
    assert result["refused"].startswith("A layer switched on could not be loaded or verified")
    assert result["requests"] == 2
