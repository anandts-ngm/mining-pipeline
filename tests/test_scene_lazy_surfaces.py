"""A ground image is drawn where the terrain reaches it; hidden, it is neither read nor held on
the graphics card, and one let go while it loads is not made."""

import json

import numpy as np
import pytest

from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import png_data_uri
from tests.helpers.browser import (
    FIRST_DRAW,
    before_first_draw,
    browser_result,
    require_browser,
    require_node,
    run_node,
)
from tests.helpers.scenes import _scene


def test_a_ground_image_is_drawn_where_the_terrain_reaches_it_and_unsupported_beyond(tmp_path):
    """An image far larger than the terrain is drawn over the terrain it reaches (placed by its
    whole extent, test_scene_ground_textures); one the terrain does not reach is not drawn and
    says why; neither record is changed."""

    node = require_node("a ground image is drawn where the terrain reaches it")
    scene = _scene()
    scene["surfaces"] = [
        {"name": "Large remote tile", "extent": [0, 0, 10000, 10000], "image": "native"},
        {
            "name": "Outside local terrain",
            "extent": [20000, 20000, 30000, 30000],
            "image": "native",
        },
    ]
    page = render_scene_html(scene)
    source = page[page.index("const terrainX = ") : page.index("let surfaceIndex = ")]
    prefix = r"""
const assert=require('node:assert/strict');
const TER={extent:[1000,2000,1010,2010],nx:3,ny:3,display_fallback:null};
const TZ=Float64Array.from({length:9},(_,k)=>500+.01*(1000+5*(k%3))+.02*(2000+5*Math.floor(k/3)));
"""
    checks = r"""
assert.deepEqual([surfaces[0].drawn,surfaces[0].status],[true,'idle'],'The tile over the terrain is not drawn');
assert.deepEqual([surfaces[1].drawn,surfaces[1].status],[false,'unsupported'],'A tile beyond the terrain invented ground support');
assert.deepEqual(S.surfaces[0].extent,[0,0,10000,10000],'Original image registration changed');
console.log('PASS');
"""
    run_node(
        node,
        tmp_path,
        "const S=" + json.dumps(scene) + ";" + prefix + source + checks,
        name="remote_tile.js",
        timeout=20,
    )


def _portfolio():
    scene = _scene()
    scene["surfaces"] = [
        {
            "name": f"Source band {index}",
            "extent": [-100, -100, 100, 100],
            "image": png_data_uri(np.full((2, 2, 4), [index % 256, 40, 90, 255], dtype=np.uint8)),
            "visible_default": index == 0,
            "role": "derived_result",
            "scientific_metadata": {"source_sha256": f"original-{index}"},
            "legend": {"kind": "rgb", "bands": [4, 2, 1]},
        }
        for index in range(500)
    ]
    return scene


#: Ahead of the page's own scripts: counts each image the page or three.js decodes.
IMAGE_PROBE = r"""<script>
window.imageProbe={made:0};
(()=>{const Original=window.Image;window.Image=function(...args){imageProbe.made++;return new Original(...args);};})();
</script>"""

SELECTION = r"""
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={},check=(condition,message)=>{if(!condition)throw Error(message);};
 const settle=async()=>{for(let k=0;k<200;k++){draw();if(three.pending()===0)return;await new Promise(r=>setTimeout(r,20));}throw Error('the ground image did not arrive');};
 const choose=index=>{drape.value=String(index);drape.dispatchEvent(new Event('change'));};
 try{
  const original=JSON.stringify(S.surfaces);
  await settle();
  check(imageProbe.made===1,'Hidden previews are eagerly decoded: '+imageProbe.made);
  check(three.state('ground:0')==='ready','The image shown at opening is not drawn');
  const held=three.stats().textures;
  // Chosen and let go before it arrives, an image is not made.
  choose(42);choose(43);await settle();
  check(three.state('ground:42')==='idle'&&three.state('ground:43')==='ready','An image let go while loading was made');
  check(three.stats().textures===held,'An abandoned image is held on the card');
  for(const index of [499,1,42,0,499]){choose(index);await settle();
   check(three.state('ground:'+index)==='ready','The image chosen is not drawn');
   check(three.stats().textures===held,'Choosing images holds more than one on the card');}
  choose(-1);await settle();check(three.state('ground:499')==='idle'&&three.stats().textures===held-1,'None retained the image');
  choose(7);await settle();
  document.getElementById('alp').value='0';document.getElementById('alp').dispatchEvent(new Event('input'));await settle();
  check(three.state('ground:7')==='idle'&&three.stats().textures===held-1,'A ground at no opacity retained its image');
  check(JSON.stringify(S.surfaces)===original,'Rendering modified scientific source records');
  result.passed=true;
 }catch(error){result.error=String(error&&error.stack||error);}
 const output=document.createElement('pre');output.id='selection';output.textContent=JSON.stringify(result);document.body.append(output);
},100));
"""


def test_surface_selection_holds_one_image_and_lets_go_of_one_chosen_away_while_loading(
    tmp_path,
):
    """Of 500 ground images only the one shown is decoded at opening; one chosen and left before
    it arrives is never made; however often the reader chooses, one image at most is held on
    the graphics card, and none while None is chosen or the ground has no opacity."""

    browser = require_browser("ground image selection holds one image")
    page = before_first_draw(render_scene_html(_portfolio()), SELECTION)
    assert page.count("<head>") == 1
    page = page.replace("<head>", "<head>" + IMAGE_PROBE)
    result = browser_result(browser, tmp_path, page, "selection", budget_ms=10000, timeout=90)
    assert result == {"passed": True}, result


@pytest.mark.parametrize("storage_unavailable", [False, True])
@pytest.mark.parametrize("restore_opacity", [0.0, 0.6])
def test_offline_browser_restores_after_actual_context_loss_without_hidden_uploads(
    tmp_path, storage_unavailable, restore_opacity
):
    browser = require_browser(
        "offline browser restores after actual context loss without hidden uploads"
    )
    page = render_scene_html(_portfolio())
    instrumentation = r"""
<script>
window.rasterProbe={images:[],uploads:[],live:new Set()};
const OriginalImage=window.Image;
window.Image=function(...args){const image=new OriginalImage(...args);rasterProbe.images.push(image);return image;};
// three.js stores an image's levels with texStorage2D and copies its pixels in with
// texSubImage2D, or uploads it with texImage2D: either way the image is the call's last argument.
const proto=WebGL2RenderingContext.prototype,remove=proto.deleteTexture,bind=proto.bindTexture;
let boundTexture=null;
proto.bindTexture=function(target,texture){if(target===this.TEXTURE_2D)boundTexture=texture;return bind.call(this,target,texture);};
for(const name of ['texImage2D','texSubImage2D']){const upload=proto[name];proto[name]=function(...args){const image=args.at(-1);if(image instanceof HTMLImageElement){
 const canvas=document.createElement('canvas');canvas.width=image.naturalWidth;canvas.height=image.naturalHeight;
 const context=canvas.getContext('2d');context.drawImage(image,0,0);
 rasterProbe.uploads.push({source:image.src,pixel:Array.from(context.getImageData(0,0,1,1).data)});
 rasterProbe.live.add(boundTexture);
}return upload.apply(this,args);};}
proto.deleteTexture=function(texture){rasterProbe.live.delete(texture);return remove.call(this,texture);};
if(STORAGE_UNAVAILABLE)Object.defineProperty(window,'sessionStorage',{get(){throw new DOMException('Storage unavailable','SecurityError');}});
</script>
"""
    page = page.replace(
        '<script id="scene"',
        instrumentation.replace("STORAGE_UNAVAILABLE", str(storage_unavailable).lower())
        + '<script id="scene"',
    )
    checks = r"""
const storageUnavailable=STORAGE_UNAVAILABLE;
const restoreOpacity=RESTORE_OPACITY;
const expect=(condition,message)=>{if(!condition)throw Error(message);};
const wait=async predicate=>{for(let i=0;i<100;i++){if(predicate())return;await new Promise(resolve=>setTimeout(resolve,20));}throw Error('Timed out waiting for texture');};
const choose=index=>{drape.value=String(index);drape.dispatchEvent(new Event('change'));};
const arrived=index=>three.state('ground:'+index)==='ready';
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={},context=canvas.getContext('webgl2');
 try{
  const phase=window.name?JSON.parse(window.name):null;
  if(phase){
   expect(phase.recovering,'Invalid recovery phase');
   const expectedUploads=!storageUnavailable&&phase.surfaceOpacity===0?0:1;
   if(expectedUploads)await wait(()=>rasterProbe.uploads.length===expectedUploads);
   expect(rasterProbe.images.length===expectedUploads,'Recovery decoded hidden images');
   const expectedIndex=storageUnavailable?0:499;
   expect(surfaceIndex===expectedIndex,'Drape selection was not recovered');
   if(expectedUploads)expect(rasterProbe.uploads[0].source===S.surfaces[expectedIndex].image,'Wrong embedded image after restore');
   expect(JSON.stringify(S.surfaces)===phase.sources,'Source records changed during recovery');
   if(!storageUnavailable){
    expect(!visible[0]&&!geoVisible[0],'Layer toggles were not recovered');
    expect(vexag===1.7&&bodyAlpha===.65&&groundOpacity===phase.surfaceOpacity,'Display settings were not recovered');
    expect(JSON.stringify(camera.view())===JSON.stringify(phase.camera),'Camera was not recovered');
    expect(panels.open===null&&document.getElementById('dock').hidden,'Panel state was not recovered');
   }
   expect(rasterProbe.live.size===expectedUploads,'Recovery leaked raster textures');
   const hiddenUploads=rasterProbe.uploads.length;draw();draw();
   expect(rasterProbe.uploads.length===hiddenUploads,'Draw repeated the upload');
   if(!expectedUploads){document.getElementById('alp').value='.6';document.getElementById('alp').dispatchEvent(new Event('input'));await wait(()=>arrived(expectedIndex));expect(rasterProbe.live.size===1,'Restored opacity did not upload selected source');}
   inspector.inspect('hole:0');expect(document.getElementById('feature-inspector').dataset.feature==='hole:0','Recovered inspector failed');
   expect(context.getError()===context.NO_ERROR,'Restored renderer has a WebGL error');
   window.name='';result.passed=true;
  }else{
   await wait(()=>rasterProbe.uploads.length===1);
   expect(rasterProbe.images.length===1,'Hidden previews decoded at initialization');
   expect(rasterProbe.uploads[0].source===S.surfaces[0].image,'Wrong default preview');
   for(const index of [42,499,0,499]){choose(index);await wait(()=>arrived(index));expect(rasterProbe.live.size===1,'Toggle leaked a texture');expect(rasterProbe.uploads.at(-1).pixel.join(',')===[index%256,40,90,255].join(','),'Preview pixel values changed');}
   choose(-1);expect(rasterProbe.live.size===0,'None retained the texture');
   choose(499);await wait(()=>arrived(499));
   document.querySelector('input[data-i="0"]').click();
   document.getElementById('vex').value='1.7';document.getElementById('vex').dispatchEvent(new Event('input'));
   document.getElementById('body-alpha').value='.65';document.getElementById('body-alpha').dispatchEvent(new Event('input'));
   camera.rotate(7,-3);camera.pan(4,-6,canvas.clientHeight);camera.zoom(123);camera.rotate(-2,1);
   document.getElementById('dock-close').click();draw();
   const pixels=new Uint8Array(canvas.width*canvas.height*4);context.readPixels(0,0,canvas.width,canvas.height,context.RGBA,context.UNSIGNED_BYTE,pixels);
   expect(pixels.some((value,index)=>index%4!==3&&value>70),'Raster scene rendered blank');
   expect(context.getError()===context.NO_ERROR,'Selected raster renderer has a WebGL error');
   document.getElementById('alp').value=String(restoreOpacity);document.getElementById('alp').dispatchEvent(new Event('input'));
   const extension=context.getExtension('WEBGL_lose_context');expect(extension,'Browser cannot exercise context loss');
   window.name=JSON.stringify({recovering:true,camera:camera.view(),sources:JSON.stringify(S.surfaces),surfaceOpacity:groundOpacity});
   canvas.addEventListener('webglcontextlost',()=>setTimeout(()=>extension.restoreContext(),60),{once:true});
   extension.loseContext();return;
  }
 }catch(error){result.error=String(error);}
 const output=document.createElement('pre');output.id='lazy-raster-result';output.textContent=JSON.stringify(result);document.body.append(output);
},100));
"""
    page = page.replace(
        FIRST_DRAW,
        checks.replace("STORAGE_UNAVAILABLE", str(storage_unavailable).lower()).replace(
            "RESTORE_OPACITY", str(restore_opacity)
        )
        + FIRST_DRAW,
    )
    path = tmp_path / "offline_portfolio.html"
    path.write_text(page, encoding="utf8")
    report = browser_result(
        browser,
        tmp_path,
        path.read_text(encoding="utf8"),
        "lazy-raster-result",
        path=path,
        window="900,700",
        budget_ms=10000,
        timeout=50,
    )
    assert report == {"passed": True}, report
