"""Packaged local scene assets remain lazy, inspectable and source preserving."""

import copy
import hashlib
import json

import numpy as np

from mining_pipeline.core.datasets.scene_transport import (
    read_scene_payload,
    scene_asset_dependencies,
)
from mining_pipeline.products.scene_assets import write_scene_document
from mining_pipeline.products.scene_compose import textured_mesh
from tests.helpers.browser import FIRST_DRAW, browser_result, require_browser
from tests.helpers.scenes import _scene

_INSTRUMENTATION = r"""
<script>
window.assetProbe={images:[],uploads:[],textures:new Set(),maximumTextures:0,
 scripts:[],pendingScripts:new Set(),heldScripts:[],paused:new Set(),forbidden:[],errors:[]};
window.addEventListener('error',event=>assetProbe.errors.push(String(event.message)));
window.addEventListener('unhandledrejection',event=>assetProbe.errors.push(String(event.reason)));
window.fetch=()=>{assetProbe.forbidden.push('fetch');throw Error('Packaged viewer requested fetch');};
XMLHttpRequest.prototype.open=function(){assetProbe.forbidden.push('XMLHttpRequest');throw Error('Packaged viewer requested XHR');};
const originalImage=window.Image;
window.Image=function(...args){const image=new originalImage(...args);assetProbe.images.push(image);return image;};
const appendScript=Node.prototype.appendChild,removeElement=Element.prototype.remove;
Node.prototype.appendChild=function(child){if(child.tagName==='SCRIPT'&&child.src){
 const url=new URL(child.src);if(url.protocol!=='file:'||url.hostname){assetProbe.forbidden.push(child.src);throw Error('Nonlocal asset script');}
 assetProbe.scripts.push({source:child.src,script:child});assetProbe.pendingScripts.add(child);
 if(assetProbe.paused.has(child.src)){assetProbe.heldScripts.push({parent:this,script:child});return child;}
}return appendScript.call(this,child);};
Element.prototype.remove=function(){assetProbe.pendingScripts.delete(this);return removeElement.call(this);};
assetProbe.release=source=>{assetProbe.paused.delete(source);for(let i=assetProbe.heldScripts.length-1;i>=0;i--){
 const item=assetProbe.heldScripts[i];if(item.script.src===source){assetProbe.heldScripts.splice(i,1);appendScript.call(item.parent,item.script);}}};
// three.js stores an image's levels with texStorage2D and copies its pixels in with
// texSubImage2D, or uploads it with texImage2D: either way the image is the call's last argument.
const proto=WebGL2RenderingContext.prototype,originalBind=proto.bindTexture,originalDeleteTexture=proto.deleteTexture;
let currentTexture=null;
proto.bindTexture=function(target,texture){if(target===this.TEXTURE_2D)currentTexture=texture;return originalBind.call(this,target,texture);};
for(const name of ['texImage2D','texSubImage2D']){const originalUpload=proto[name];proto[name]=function(...args){const image=args.at(-1);if(image instanceof HTMLImageElement){
 if(!image.src.startsWith('data:image/')){assetProbe.forbidden.push(image.src);throw Error('Nonembedded image');}
 const canvas=document.createElement('canvas');canvas.width=image.naturalWidth;canvas.height=image.naturalHeight;
 const context=canvas.getContext('2d');context.drawImage(image,0,0);
 assetProbe.uploads.push({source:image.src,pixel:Array.from(context.getImageData(0,0,1,1).data)});
 assetProbe.textures.add(currentTexture);assetProbe.maximumTextures=Math.max(assetProbe.maximumTextures,assetProbe.textures.size);
}return originalUpload.apply(this,args);};}
proto.deleteTexture=function(texture){assetProbe.textures.delete(texture);return originalDeleteTexture.call(this,texture);};
</script>
"""


_CHECKS = r"""
(() => {
const originalSceneDocument=JSON.stringify(S);
const expectedRing=EXPECTED_RING;
const expectedImages=EXPECTED_IMAGES,expectedPixels=EXPECTED_PIXELS;
const expect=(condition,message)=>{if(!condition)throw Error(message);};
const wait=async(predicate,message)=>{for(let i=0;i<200;i++){if(predicate())return;await new Promise(resolve=>setTimeout(resolve,20));}throw Error('Timed out: '+message);};
const section=(index,enabled)=>{const checkbox=document.querySelector(`input[data-tx="Preview ${index}"]`);checkbox.checked=enabled;checkbox.dispatchEvent(new Event('change'));};
const uploaded=count=>()=>{draw();return assetProbe.uploads.length===count;};
const toggle=enabled=>{const checkbox=document.querySelector('input[data-ov="0"]');checkbox.checked=enabled;checkbox.dispatchEvent(new Event('change'));};
const assetURL=ref=>new URL(ref.scene_asset.path,document.baseURI).href;
const requestCount=url=>assetProbe.scripts.filter(item=>item.source===url).length;
const overlayDrawn=()=>three.stats().geometries;
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
 try{
  expect(location.protocol==='file:'&&isSecureContext,'Local secure context is unavailable');
  const hiddenImageURL=assetURL(S.textured[1].image),overlayURL=assetURL(S.overlays[0].rings);
  await wait(uploaded(1),'shown section image upload');
  expect(assetProbe.images.length===1,'Hidden section image decoded or uploaded at startup');
  expect(assetProbe.textures.size===1,'Shown section has no resident texture');
  expect(assetProbe.uploads[0].source===expectedImages[0],'Shown verified payload changed');
  expect(JSON.stringify(assetProbe.uploads[0].pixel)===JSON.stringify(expectedPixels[0]),'Shown section pixels changed');
  expect(requestCount(hiddenImageURL)===0&&requestCount(overlayURL)===0,'Hidden asset requested at startup');
  expect(overlayFeatures.length===0&&overlayRings[0]==null,'Hidden overlay allocated resources at startup');
  const initialUploads=assetProbe.uploads.length,initialImages=assetProbe.images.length;
  draw();draw();expect(assetProbe.uploads.length===initialUploads,'Draw repeats the shown upload');

  // A section switched off lets its picture go.
  section(0,false);draw();expect(assetProbe.textures.size===0,'A section switched off retains its texture');
  // A section switched off while its picture is still on its way never decodes it.
  assetProbe.paused.add(hiddenImageURL);section(1,true);
  await wait(()=>{draw();return assetProbe.heldScripts.length===1;},'held section image request');
  section(1,false);draw();
  assetProbe.release(hiddenImageURL);await wait(()=>assetProbe.pendingScripts.size===0,'cancelled image asset verification');
  draw();
  expect(assetProbe.uploads.length===initialUploads&&assetProbe.images.length===initialImages,'Stale asset callback decoded or uploaded a cancelled raster');
  expect(assetProbe.textures.size===0,'Cancelled raster owns a texture');

  section(1,true);await wait(uploaded(initialUploads+1),'hidden section image');
  expect(assetProbe.uploads.at(-1).source===expectedImages[1],'Switched-on section payload changed');
  expect(JSON.stringify(assetProbe.uploads.at(-1).pixel)===JSON.stringify(expectedPixels[1]),'Switched-on section pixels changed');
  expect(assetProbe.textures.size===1,'One section shown retains more than one texture');
  section(1,false);draw();expect(assetProbe.textures.size===0,'A section switched off retains a raster texture');
  for(const index of [0,1,0,1]){const before=assetProbe.uploads.length;section(index,true);await wait(uploaded(before+1),'repeated section image');
   expect(assetProbe.textures.size===1,'Repeated switching leaks raster textures');
   expect(JSON.stringify(assetProbe.uploads.at(-1).pixel)===JSON.stringify(expectedPixels[index]),'Repeated switching changes pixels');
   section(index,false);draw();expect(assetProbe.textures.size===0,'A section switched off again retains a texture');}
  expect(assetProbe.images.every(image=>!image.getAttribute('src')&&image.onload===null&&image.onerror===null),'Decoded images retain sources or callbacks');
  const baseGeometries=overlayDrawn();

  assetProbe.paused.add(overlayURL);toggle(true);toggle(false);
  expect(assetProbe.heldScripts.length===1,'Overlay cancellation did not hold its asset');
  assetProbe.release(overlayURL);await wait(()=>assetProbe.pendingScripts.size===0,'cancelled overlay asset verification');
  expect(overlayFeatures.length===0&&overlayRings[0]==null,'Stale overlay callback installs hidden geometry');
  expect(overlayDrawn()===baseGeometries,'Cancelled overlay was drawn');
  const screen=()=>project(-40,-40,GZ(-40,-40)+LIFT);
  expect(inspector.pick(screen().x,screen().y)===null,'Cancelled overlay is pickable');
  const details=document.getElementById('feature-inspector');
  for(let cycle=0;cycle<3;cycle++){
   const previousRequests=requestCount(overlayURL);toggle(true);await wait(()=>overlayStatus[0]==='ready','selected overlay');
   expect(requestCount(overlayURL)===previousRequests+1,'Completed vector payload retained in a global cache');
   expect(overlayFeatures.length===1&&overlayDrawn()===baseGeometries+1,'Selected overlay is not drawn once');
   expect(JSON.stringify(overlayRings[0][0])===JSON.stringify(expectedRing),'Verified vector attributes or coordinates changed');
   expect(inspector.pick(screen().x,screen().y)?.key==='overlay:0:0','Loaded overlay is absent from GPU picking');
   inspector.inspect('overlay:0:0');expect(!details.hidden&&details.dataset.feature==='overlay:0:0','Loaded overlay inspector did not open');
   for(const value of ['Хэсэг уул source feature','source-row-0001','EPSG:32649','diagnostic only; not drill support','e'.repeat(64)]){
    expect(details.textContent.includes(value),'Inspector lost source qualification or identity: '+value);}
   toggle(false);expect(details.hidden,'Hidden overlay retains a pinned inspector');
   expect(overlayFeatures.length===0&&overlayRings[0]==null,'Hidden overlay retains its decoded rings');
   expect(inspector.pick(screen().x,screen().y)===null,'Hidden overlay retains a GPU picking registration');
  }
  expect(JSON.stringify(S)===originalSceneDocument,'Rendering mutated source metadata or asset references');
  expect(assetProbe.maximumTextures===1,'More than one raster texture was resident');
  expect(assetProbe.pendingScripts.size===0&&document.querySelectorAll('script[src]').length===0,'Asset script resources remain attached');
  expect(assetProbe.forbidden.length===0,'Viewer attempted a network operation');
  expect(assetProbe.errors.length===0,'Viewer produced script or promise errors: '+assetProbe.errors.join('; '));
  const context=canvas.getContext('webgl2');expect(context.getError()===context.NO_ERROR,'Packaged viewer produced a WebGL error');
  result.passed=true;result.maximum_raster_textures=assetProbe.maximumTextures;
  result.remaining_overlay_features=overlayFeatures.length;result.cancelled_asset_callbacks_rejected=true;
 }catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='packaged-asset-result';output.textContent=JSON.stringify(result);document.body.append(output);
},100));
})();
"""


def test_packaged_file_scene_preserves_assets_picks_and_bounded_gpu_lifetimes(tmp_path):
    browser = require_browser(
        "packaged file scene preserves assets picks and bounded gpu lifetimes"
    )
    scene = _scene()
    scene["bodies"] = []
    scene["drillholes"] = []
    scene["geology"] = []
    pixels = [[17, 41, 93, 255], [203, 61, 7, 255]]
    # Two upright sections behind the overlay, each its own layer, only the first shown at opening.
    corners = [[-100, 80, -60], [100, 80, -60], [100, 80, 0], [-100, 80, 0]]
    scene["textured"] = [
        textured_mesh(
            f"Qualified preview {index}", f"Preview {index}", corners, [[0, 1, 2], [0, 2, 3]],
            [[0, 0], [1, 0], [1, 1], [0, 1]], np.full((2, 2, 4), pixel, dtype=np.uint8),
            legend={}, visible=index == 0,
        )
        for index, pixel in enumerate(pixels)
    ]  # fmt: skip
    images = [record["image"] for record in scene["textured"]]
    ring = {
        "cls": "source",
        "pts": [[-60, -40], [-20, -40]],
        "label": "Хэсэг уул source feature",
        "attributes": {
            "source_id": "source-row-0001",
            "source_sha256": "e" * 64,
            "source_record": 12,
            "value": 1.0000000000000002,
            "missing": None,
            "empty": "",
            "nested": {"unit": "ppm", "censored": False},
        },
    }
    scene["overlays"] = [
        {
            "name": "Qualified source overlay",
            "visible_default": False,
            "classes": [{"key": "source", "colour": [0.1, 0.9, 0.2]}],
            "rings": [ring],
            "role": "observation",
            "qualification": "diagnostic only; not drill support",
            "scientific_metadata": {"crs": "EPSG:32649", "source_sha256": "e" * 64},
        }
    ]
    original_scene = copy.deepcopy(scene)
    path = tmp_path / "packaged_scene.html"
    write_scene_document(path, scene, asset_threshold_bytes=0)
    transported = read_scene_payload(path, hydrate=False)
    assert all("scene_asset" in section["image"] for section in transported["textured"])
    assert "scene_asset" in transported["overlays"][0]["rings"]
    # The writer packs the sections' geometry for the page (scene_assets); all else, their
    # pictures among it, reads back as given.
    written = read_scene_payload(path)
    assert {**written, "textured": None} == {**original_scene, "textured": None}
    assert [section["image"] for section in written["textured"]] == images
    dependencies = scene_asset_dependencies(transported, path.parent)
    hashes = {asset: hashlib.sha256(asset.read_bytes()).hexdigest() for asset in dependencies}
    # The two sections' pictures, the geometry they share (one file, its content being the
    # same) and the overlay's rings.
    assert len(hashes) == 4
    page = path.read_text(encoding="utf8")
    marker = '<script id="scene"'
    assert page.count(marker) == 1
    page = page.replace(marker, _INSTRUMENTATION + marker, 1)
    marker = FIRST_DRAW
    assert page.count(marker) == 1
    checks = (
        _CHECKS.replace("EXPECTED_RING", json.dumps(ring, ensure_ascii=True))
        .replace("EXPECTED_IMAGES", json.dumps(images))
        .replace("EXPECTED_PIXELS", json.dumps(pixels))
    )
    path.write_text(page.replace(marker, checks + marker, 1), encoding="utf8")
    report = browser_result(
        browser,
        tmp_path,
        path.read_text(encoding="utf8"),
        "packaged-asset-result",
        path=path,
        window="900,700",
        budget_ms=15000,
        timeout=50,
    )
    assert report == {
        "passed": True,
        "maximum_raster_textures": 1,
        "remaining_overlay_features": 0,
        "cancelled_asset_callbacks_rejected": True,
    }, report
    assert hashes == {
        asset: hashlib.sha256(asset.read_bytes()).hexdigest() for asset in dependencies
    }
    assert read_scene_payload(path) == written
    assert scene == original_scene
