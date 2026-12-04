"""Hidden raster previews allocate no decoded images or GPU textures."""

import json

import numpy as np
import pytest

from mining_pipeline.products.scene_browser import render_scene_html
from mining_pipeline.products.scene_compose import png_data_uri
from tests.helpers.browser import (
    FIRST_DRAW,
    browser_result,
    require_browser,
    require_node,
    run_node,
)
from tests.helpers.scenes import _scene


def test_remote_tile_mesh_clips_to_local_terrain_without_stretching_image_uv(tmp_path):
    node = require_node("remote tile mesh clips to local terrain without stretching image uv")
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
    source = page[page.index("const terrainX = ") : page.index("// Ground elevation for")]
    prefix = r"""
const assert=require('node:assert/strict');
const TER={extent:[1000,2000,1010,2010],nx:3,ny:3,display_fallback:null};
const TZ=Float64Array.from({length:9},(_,k)=>500+.01*(1000+5*(k%3))+.02*(2000+5*Math.floor(k/3)));
let images=0,allocations=0,contextLost=false,textureGeneration=0,groundOpacity=.6;const SZ=0;
const gl={ELEMENT_ARRAY_BUFFER:1,UNSIGNED_SHORT:2,UNSIGNED_INT:3,MAX_TEXTURE_SIZE:4,getParameter:()=>4096,getExtension:()=>null,
 createTexture:()=>{allocations++;return {};},deleteTexture:()=>{}};
const document={getElementById:()=>null};class Image{constructor(){images++;}}
const buf=x=>x,positionBuffer=x=>x,ownGL=true,ownWebGL=make=>make();
function draw(){}
"""
    checks = r"""
const mesh=surfaces[0];assert.ok(mesh.count>0,'Full raster tessellation omitted the small supported terrain patch');
drapeBuffers(mesh.shape);assert.equal(mesh.shape.ib.length,mesh.count);
const close=(actual,expected)=>assert.ok(Math.abs(actual-expected)<1e-6,`${actual} != ${expected}`);
// The vertex shader places the image by its whole extent, never by the terrain it lies on.
const [west,south,east,north]=mesh.shape.extent;
for(const k of mesh.shape.ib){const x=mesh.shape.vb[3*k],y=mesh.shape.vb[3*k+1];
 assert.ok(x>=1000&&x<=1010&&y>=2000&&y<=2010,'Drape extends beyond authoritative local terrain');
 close((x-west)/(east-west),x/10000);close(1-(y-south)/(north-south),1-y/10000);
 close(mesh.shape.vb[3*k+2],500+.01*x+.02*y);}
assert.equal(mesh.count,24,'The drape left out a ground cell under it');
assert.equal(surfaces[1].count,0,'Nonoverlapping remote tile invented ground support');
surfaceIndex=1;syncSurfaceTexture();assert.equal(images,0,'Unsupported raster was decoded');assert.equal(allocations,0,'Unsupported raster allocated a texture');
assert.equal(surfaces[1].status,'unsupported');
assert.deepEqual(S.surfaces[0].extent,[0,0,10000,10000],'Original image registration changed');
console.log('PASS');
"""
    run_node(
        node,
        tmp_path,
        "const S=" + json.dumps(scene) + ";" + prefix + source + checks,
        name="remote_tile_mesh.js",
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


def test_surface_selection_bounds_resources_and_rejects_cancelled_image_callbacks(tmp_path):
    node = require_node("surface selection bounds resources and rejects cancelled image callbacks")
    scene = _portfolio()
    page = render_scene_html(scene)
    source = page[page.index("const terrainX = ") : page.index("// Ground elevation for")]
    prefix = r"""
const assert=require('node:assert/strict');
const images=[],live=new Set(),uploads=[];let allocated=0,deleted=0,failUpload=false;
const gl={ELEMENT_ARRAY_BUFFER:1,TEXTURE_2D:2,UNSIGNED_SHORT:3,getParameter:()=>4096,getExtension:()=>null,
 createTexture:()=>{const t={id:++allocated};live.add(t);return t;},
 deleteTexture:t=>{assert.ok(live.delete(t),'Texture deleted twice');deleted++;},
 bindTexture:()=>{},pixelStorei:()=>{},texParameteri:()=>{},generateMipmap:()=>{},isContextLost:()=>false,
 texImage2D:(...args)=>{if(failUpload)throw Error('Rejected upload');uploads.push(args.at(-1).src);}};
class Image{constructor(){images.push(this);this.naturalWidth=this.naturalHeight=2;}removeAttribute(name){assert.equal(name,'src');this.src='';}}
const document={getElementById:()=>null};
const buf=x=>x,positionBuffer=x=>x,SZ=100,TER=null,ownGL=true,ownWebGL=make=>make();
let contextLost=false,textureGeneration=0,groundOpacity=.6;function draw(){}
// The portfolio's surfaces are pictures, which the page draws as images; a surface drawn from its
// values has its own tests (test_scene_value_drape).
const valueDrape={drawn:()=>false,release:()=>{}},valueDrapeGL={release:()=>{}};
"""
    checks = r"""
const original=JSON.stringify(S.surfaces);
assert.equal(images.length,0,'Hidden previews are eagerly decoded');
assert.equal(allocated,0,'Hidden previews eagerly allocate textures');
assert.equal(surfaceIndex,0);syncSurfaceTexture();
assert.equal(images.length,1);assert.equal(allocated,0,'A pending image owns no texture');
const abandoned=images[0].onload;surfaceIndex=42;syncSurfaceTexture();abandoned();
assert.equal(allocated,0,'Cancelled callback allocated a hidden texture');
assert.equal(images.length,2);images[1].onload();
assert.equal(allocated,1);assert.equal(live.size,1);assert.equal(uploads[0],S.surfaces[42].image);
assert.equal(surfaces[42].image,null,'Decoded image is retained after upload');
for(let i=0;i<20;i++)syncSurfaceTexture();assert.equal(allocated,1);
groundOpacity=0;syncSurfaceTexture();assert.equal(live.size,0);assert.equal(deleted,1);
groundOpacity=.6;syncSurfaceTexture();images.at(-1).onload();assert.equal(live.size,1);
for(const index of [499,1,42,0,499]){surfaceIndex=index;syncSurfaceTexture();images.at(-1).onload();assert.equal(live.size,1);}
surfaceIndex=-1;syncSurfaceTexture();assert.equal(live.size,0);
surfaceIndex=50;syncSurfaceTexture();failUpload=true;images.at(-1).onload();
assert.equal(live.size,0,'A rejected upload leaked its texture');assert.equal(surfaces[50].status,'error');
syncSurfaceTexture();assert.equal(live.size,0);failUpload=false;releaseSurfaceTexture(50);syncSurfaceTexture();images.at(-1).onload();
assert.equal(live.size,1);surfaceIndex=51;syncSurfaceTexture();const stale=images.at(-1).onload;
contextLost=true;textureGeneration++;surfaces.forEach((_,i)=>releaseSurfaceTexture(i));
const before=allocated;stale();assert.equal(allocated,before,'Lost-context callback allocated a texture');
contextLost=false;requestedSurfaceIndex=-1;syncSurfaceTexture();images.at(-1).onload();assert.equal(live.size,1);
assert.equal(JSON.stringify(S.surfaces),original,'Rendering modified scientific source records');
S.surfaces.forEach(s=>s.visible_default=false);
assert.equal(surfaces.findIndex((_,i)=>S.surfaces[i].visible_default!==false),-1);
console.log(JSON.stringify({hidden_surfaces:499,maximum_live_textures:1,passed:true}));
"""
    result = run_node(
        node,
        tmp_path,
        "const S=" + json.dumps(scene) + ";" + prefix + source + checks,
        name="surface_lifecycle.js",
        timeout=20,
    )
    assert json.loads(result.stdout) == {
        "hidden_surfaces": 499,
        "maximum_live_textures": 1,
        "passed": True,
    }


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
const upload=WebGLRenderingContext.prototype.texImage2D;
const remove=WebGLRenderingContext.prototype.deleteTexture;
const bind=WebGLRenderingContext.prototype.bindTexture;
let boundTexture=null;
WebGLRenderingContext.prototype.bindTexture=function(target,texture){if(target===this.TEXTURE_2D)boundTexture=texture;return bind.call(this,target,texture);};
WebGLRenderingContext.prototype.texImage2D=function(...args){const image=args.at(-1);if(image instanceof HTMLImageElement){
 const canvas=document.createElement('canvas');canvas.width=image.naturalWidth;canvas.height=image.naturalHeight;
 const context=canvas.getContext('2d');context.drawImage(image,0,0);
 rasterProbe.uploads.push({source:image.src,pixel:Array.from(context.getImageData(0,0,1,1).data)});
 rasterProbe.live.add(boundTexture);
}return upload.apply(this,args);};
WebGLRenderingContext.prototype.deleteTexture=function(texture){rasterProbe.live.delete(texture);return remove.call(this,texture);};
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
window.addEventListener('load',()=>setTimeout(async()=>{
 const result={};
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
   if(!expectedUploads){document.getElementById('alp').value='.6';document.getElementById('alp').dispatchEvent(new Event('input'));await wait(()=>surfaces[expectedIndex].tex);expect(rasterProbe.live.size===1,'Restored opacity did not upload selected source');}
   inspector.inspect('hole:0');expect(document.getElementById('feature-inspector').dataset.feature==='hole:0','Recovered inspector failed');
   expect(gl.getError()===gl.NO_ERROR,'Restored renderer has a WebGL error');
   window.name='';result.passed=true;
  }else{
   await wait(()=>rasterProbe.uploads.length===1);
   expect(rasterProbe.images.length===1,'Hidden previews decoded at initialization');
   expect(rasterProbe.uploads[0].source===S.surfaces[0].image,'Wrong default preview');
   for(const index of [42,499,0,499]){choose(index);await wait(()=>surfaces[index].tex);expect(rasterProbe.live.size===1,'Toggle leaked a texture');expect(rasterProbe.uploads.at(-1).pixel.join(',')===[index%256,40,90,255].join(','),'Preview pixel values changed');}
   choose(-1);expect(rasterProbe.live.size===0,'None retained the texture');
   choose(499);await wait(()=>surfaces[499].tex);
   document.querySelector('input[data-i="0"]').click();
   document.getElementById('vex').value='1.7';document.getElementById('vex').dispatchEvent(new Event('input'));
   document.getElementById('body-alpha').value='.65';document.getElementById('body-alpha').dispatchEvent(new Event('input'));
   camera.rotate(7,-3);camera.pan(4,-6,canvas.clientHeight);camera.zoom(123);camera.rotate(-2,1);
   document.getElementById('dock-close').click();draw();
   const pixels=new Uint8Array(canvas.width*canvas.height*4);gl.readPixels(0,0,canvas.width,canvas.height,gl.RGBA,gl.UNSIGNED_BYTE,pixels);
   expect(pixels.some((value,index)=>index%4!==3&&value>70),'Raster scene rendered blank');
   expect(gl.getError()===gl.NO_ERROR,'Selected raster renderer has a WebGL error');
   document.getElementById('alp').value=String(restoreOpacity);document.getElementById('alp').dispatchEvent(new Event('input'));
   const extension=gl.getExtension('WEBGL_lose_context');expect(extension,'Browser cannot exercise context loss');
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
        headless="--headless",
    )
    assert report == {"passed": True}, report
