"""How the 3-D view uploads a ground image: its own pixels in a power-of-two texture, each pixel
drawn whole close up, mipmapped and filtered anisotropically far off when continuous, and kept one
class per pixel when it is a class map."""

from mining_pipeline.products.scene_browser import render_scene_html
from tests.helpers.browser import require_node, run_node
from tests.helpers.scenes import _scene

# A WebGL context that records what is uploaded and how it is filtered, and a 2-D canvas that
# copies pixels by nearest neighbour, which is all the upload asks of it.
PREFIX = r"""
const assert=require('node:assert/strict');
const MAX=Number(process.env.MAX_TEXTURE||4096);
const calls=[],ownWebGL=make=>make();
const gl={TEXTURE_2D:1,RGBA:2,UNSIGNED_BYTE:3,UNPACK_FLIP_Y_WEBGL:4,UNPACK_PREMULTIPLY_ALPHA_WEBGL:5,
 TEXTURE_WRAP_S:6,TEXTURE_WRAP_T:7,CLAMP_TO_EDGE:8,TEXTURE_MIN_FILTER:9,TEXTURE_MAG_FILTER:10,
 LINEAR:11,NEAREST:12,LINEAR_MIPMAP_LINEAR:13,NEAREST_MIPMAP_NEAREST:14,MAX_TEXTURE_SIZE:15,
 getParameter:p=>p===15?MAX:p===0x84FF?16:null,
 getExtension:name=>name==='EXT_texture_filter_anisotropic'?{TEXTURE_MAX_ANISOTROPY_EXT:0x84FE,MAX_TEXTURE_MAX_ANISOTROPY_EXT:0x84FF}:null,
 bindTexture:()=>{},pixelStorei:(k,v)=>calls.push(['store',k,v]),texParameteri:(target,k,v)=>calls.push(['param',v]),
 texParameterf:(target,k,v)=>calls.push(['anisotropy',v]),generateMipmap:()=>calls.push(['mipmap']),
 texImage2D:(...args)=>calls.push(['upload',...args])};
function pixelsOf(source){return source.pixels;}
class Canvas{constructor(){this.width=0;this.height=0;}
 getContext(){const canvas=this;if(!canvas.pixels)canvas.pixels=new Uint8ClampedArray(canvas.width*canvas.height*4);
  return {imageSmoothingEnabled:true,imageSmoothingQuality:'low',
   drawImage(source,...a){const [sx,sy,sw,sh,dx,dy,dw,dh]=a.length===4?[0,0,source.width??source.naturalWidth,source.height??source.naturalHeight,...a]:a;
    const from=Uint8ClampedArray.from(pixelsOf(source)),fw=source.width??source.naturalWidth;
    for(let y=dy;y<dy+dh;y++)for(let x=dx;x<dx+dw;x++){const u=sx+Math.floor((x-dx)*sw/dw),v=sy+Math.floor((y-dy)*sh/dh);
     for(let k=0;k<4;k++)canvas.pixels[(y*canvas.width+x)*4+k]=from[(v*fw+u)*4+k];}},
   getImageData(){return {data:canvas.pixels};}};}}
const document={createElement:()=>new Canvas()};
function image(w,h,colour){const pixels=new Uint8ClampedArray(w*h*4);for(let i=0;i<w*h;i++)pixels.set(colour(i%w,Math.floor(i/w)),i*4);
 return {naturalWidth:w,naturalHeight:h,pixels};}
"""


def _source() -> str:
    page = render_scene_html(_scene())
    return page[page.index("const MAX_TEXTURE = ") : page.index("const surfaces = ")]


def test_a_continuous_ground_image_is_drawn_cell_for_cell_close_up_and_mipmapped_far_off(tmp_path):
    node = require_node("a continuous ground image is drawn cell for cell and mipmapped")
    checks = r"""
// 3 by 5 pixels fill the corner of a 4 by 8 texture, the last column and row repeated.
const ramp=image(3,5,(x,y)=>[40*x,30*y,200,255]);
const pad=uploadDrape({},ramp,false);
assert.deepEqual(pad,[0.75,0.625]);
const upload=calls.find(c=>c[0]==='upload'),canvas=upload.at(-1);
assert.equal(canvas.width,4);assert.equal(canvas.height,8);
const at=(x,y)=>Array.from(canvas.pixels.slice((y*4+x)*4,(y*4+x)*4+4));
assert.deepEqual(at(1,2),[40,60,200,255],'a pixel of the image moved');
assert.deepEqual(at(3,2),at(2,2),'the last column is not repeated');
assert.deepEqual(at(1,7),at(1,4),'the last row is not repeated');
// Colours are uploaded multiplied by their opacity and mipmapped; close up each screen pixel takes
// the image pixel it falls in, far off the levels are filtered between and anisotropically at the
// device's 16.
const store=calls.filter(c=>c[0]==='store'&&c[1]===gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL).map(c=>c[2]);
assert.deepEqual(store,[1,0]);
assert.ok(calls.some(c=>c[0]==='mipmap'));
const params=calls.filter(c=>c[0]==='param').map(c=>c[1]);
assert.deepEqual(params,[gl.CLAMP_TO_EDGE,gl.CLAMP_TO_EDGE,gl.LINEAR_MIPMAP_LINEAR,gl.NEAREST]);
assert.deepEqual(calls.filter(c=>c[0]==='anisotropy'),[['anisotropy',16]]);
// An image a record asks to blend close up (``interpolation`` ``linear``) is magnified linearly.
calls.length=0;uploadDrape({},ramp,false,false);
assert.equal(calls.filter(c=>c[0]==='param').map(c=>c[1]).at(-1),gl.LINEAR);
// An image whose sides are powers of two is uploaded as it is.
calls.length=0;assert.deepEqual(uploadDrape({},image(4,2,()=>[1,2,3,255]),false),[1,1]);
assert.equal(calls.find(c=>c[0]==='upload').at(-1).naturalWidth,4);
console.log('PASS');
"""
    run_node(node, tmp_path, PREFIX + _source() + checks, name="continuous.js")


def test_a_class_map_keeps_one_class_per_pixel_at_every_level(tmp_path):
    node = require_node("a class map keeps one class per pixel at every level")
    checks = r"""
// The commonest of four pixels, the upper left one on a tie.
const level=(values)=>classLevels(Uint32Array.from(values),2,2)[1].px[0];
assert.equal(level([1,2,2,3]),2);assert.equal(level([1,1,2,2]),1);
assert.equal(level([1,2,3,4]),1);assert.equal(level([5,2,3,2]),2);
// Two units and clear ground over 3 by 3 pixels.
const red=[200,30,30,255],blue=[30,30,200,255],clear=[0,0,0,0];
const map=image(3,3,(x,y)=>x===0?clear:y<2?red:blue);
assert.deepEqual(uploadDrape({},map,true),[0.75,0.75]);
const uploads=calls.filter(c=>c[0]==='upload');
assert.deepEqual(uploads.map(c=>[c[2],c[4],c[5]]),[[0,4,4],[1,2,2],[2,1,1]],'the mipmap chain is incomplete');
const allowed=new Set([red,blue,clear].map(c=>c.join(',')));
for(const c of uploads){const bytes=c.at(-1);for(let i=0;i<bytes.length;i+=4)
 assert.ok(allowed.has(Array.from(bytes.slice(i,i+4)).join(',')),'a level holds a colour no class has');}
const params=calls.filter(c=>c[0]==='param').map(c=>c[1]);
assert.ok(params.includes(gl.NEAREST_MIPMAP_NEAREST)&&params.includes(gl.NEAREST));
assert.ok(!params.includes(gl.LINEAR)&&!params.includes(gl.LINEAR_MIPMAP_LINEAR));
assert.equal(calls.filter(c=>c[0]==='anisotropy').length,0,'anisotropic filtering averages classes');
assert.equal(calls.filter(c=>c[0]==='mipmap').length,0,'generated mipmaps blend classes');
console.log('PASS');
"""
    run_node(node, tmp_path, PREFIX + _source() + checks, name="classes.js")


def test_an_image_larger_than_the_device_takes_is_shrunk_to_fit(tmp_path):
    node = require_node("an image larger than the device takes is shrunk to fit")
    checks = r"""
// The device takes 4 pixels a side: a continuous 8 by 2 image is shrunk to 4 by 1 and a class
// map of 8 by 8 starts at its first majority level that fits.
const shrunk=uploadDrape({},image(8,2,()=>[9,9,9,255]),false);
assert.deepEqual(shrunk,[1,1]);
let upload=calls.find(c=>c[0]==='upload');assert.equal(upload.at(-1).width,4);assert.equal(upload.at(-1).height,1);
calls.length=0;uploadDrape({},image(8,8,(x)=>x<4?[1,1,1,255]:[2,2,2,255]),true);
const uploads=calls.filter(c=>c[0]==='upload');
assert.deepEqual(uploads.map(c=>[c[2],c[4],c[5]]),[[0,4,4],[1,2,2],[2,1,1]]);
console.log('PASS');
"""
    run_node(
        node,
        tmp_path,
        "process.env.MAX_TEXTURE='4';" + PREFIX + _source() + checks,
        name="shrunk.js",
    )


def test_a_drape_takes_its_coordinates_from_its_extent_and_its_texture_share():
    """The page's shaders place a ground image by its extent and the share of its texture it
    fills, divide out the opacity its colours were stored multiplied by, and beyond its extent
    draw the terrain's own relief on the ground (a textured mesh leaves it out)."""

    page = render_scene_html(_scene())
    assert "uniform vec4 box;" in page and "uniform vec2 pad;" in page
    assert (
        "vuv=box.z>box.x?vec2((q.x-box.x)/(box.z-box.x),1.0-(q.y-box.y)/(box.w-box.y)):uv;" in page
    )
    assert (
        "c=texture2D(tex,pad.x>0.?vuv*pad:vuv);if(c.a>0.)c.rgb/=c.a;"
        "if(outside){if(ground>0)c=vec4(0.);else discard;}" in page
    )
    assert "UNPACK_PREMULTIPLY_ALPHA_WEBGL" in page
    # A surface drawn between its cell centres keeps a hard edge where its mapped cells end: its
    # interpolated opacity is taken as clear below one half and opaque from it, lying flat
    # without terrain (``ground`` below zero) as over it.
    assert "if(ground==2||ground==-2)c.a=c.a<0.5?0.:1.;if(ground>0){vec3 relief=" in page


#: Spliced in before the page's first frame: records the lighting each draw of the ground image
#: is made with and, once its texture is on the card, how it is filtered, then switches the
#: shading on and off again.
SHADING_CHECKS = r"""
const unlitAtGround=[];let unlitNow=0;
const setInteger=gl.uniform1i.bind(gl);gl.uniform1i=(location,value)=>{if(location===U.unlit)unlitNow=value;return setInteger(location,value);};
const drawElements=gl.drawElements.bind(gl);gl.drawElements=(...args)=>{const ground=surfaces[surfaceIndex];
 if(ground&&ground.shape.ib&&gl.getParameter(gl.ELEMENT_ARRAY_BUFFER_BINDING)===ground.shape.ib)unlitAtGround.push(unlitNow);return drawElements(...args);};
(function measure(){const ground=surfaces[surfaceIndex];if(!ground||ground.status!=='ready'){setTimeout(measure,20);return;}
 const frame=()=>{unlitAtGround.length=0;draw();return unlitAtGround.slice();};
 const opened=frame();gl.bindTexture(gl.TEXTURE_2D,ground.tex);
 const magnified=gl.getTexParameter(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER);
 const filters={magnification:magnified===gl.NEAREST?'nearest':magnified===gl.LINEAR?'linear':String(magnified),
  minification:gl.getTexParameter(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER)===gl.LINEAR_MIPMAP_LINEAR};
 const tick=document.getElementById('shd'),label=tick.parentElement.textContent.trim();
 unlitAtGround.length=0;tick.click();const shaded=unlitAtGround.slice();
 unlitAtGround.length=0;tick.click();const unshaded=unlitAtGround.slice();
 const out=document.createElement('pre');out.id='shading';
 out.textContent=JSON.stringify({opened,shaded,unshaded,label,filters});document.body.append(out);})();
"""


def test_a_ground_image_opens_unlit_in_its_own_colours_and_shading_is_a_display_choice(tmp_path):
    """A ground image is drawn in its legend's own colours when the page opens, each image pixel
    whole close up; Shade drapes by terrain, under Display, darkens it by the relief, and
    switched off leaves it unlit again."""

    import numpy as np

    from mining_pipeline.products.scene_compose import ground_image
    from tests.helpers.browser import before_first_draw, browser_result, require_browser

    browser = require_browser("a ground image opens unlit")
    scene = _scene()
    rgba = np.zeros((2, 2, 4), np.uint8)
    rgba[..., 0], rgba[..., 3] = [[30, 200], [90, 160]], 255
    scene["surfaces"] = [
        {"name": "Grid", "extent": [-100, -100, 100, 100], **ground_image(rgba, (0, 0, 1, 1))}
    ]
    page = before_first_draw(render_scene_html(scene), SHADING_CHECKS)
    result = browser_result(browser, tmp_path, page, "shading", budget_ms=5000, engine="webgl")
    assert result["opened"] and set(result["opened"]) == {1}
    assert result["shaded"] and set(result["shaded"]) == {0}
    assert result["unshaded"] and set(result["unshaded"]) == {1}
    assert result["label"] == "Shade drapes by terrain"
    assert result["filters"] == {"magnification": "nearest", "minification": True}


def test_a_picture_of_the_ground_is_magnified_linearly_and_a_data_drape_by_nearest_pixel(
    tmp_path,
):
    """The hillshade and a natural colour are pictures of the ground (``image_kind``
    ``picture``), blended between their pixels close up; every data image is drawn by nearest
    pixel, each of its cells whole."""

    import numpy as np

    from mining_pipeline.products.image_kinds import ImageKind
    from mining_pipeline.products.scene_compose import ground_image
    from tests.helpers.browser import before_first_draw, browser_result, require_browser

    browser = require_browser("a picture of the ground is magnified linearly")
    rgba = np.zeros((2, 2, 4), np.uint8)
    rgba[..., 1], rgba[..., 3] = [[30, 200], [90, 160]], 255
    filters = {}
    for kind in ImageKind:
        scene = _scene()
        record = ground_image(rgba, (0, 0, 1, 1), kind=kind)
        assert record["image_kind"] == kind.value
        scene["surfaces"] = [{"name": "Ground", "extent": [-100, -100, 100, 100], **record}]
        page = before_first_draw(render_scene_html(scene), SHADING_CHECKS)
        folder = tmp_path / kind.value
        folder.mkdir()
        filters[kind] = browser_result(
            browser, folder, page, "shading", budget_ms=5000, engine="webgl"
        )["filters"]
    assert filters[ImageKind.PICTURE] == {"magnification": "linear", "minification": True}
    assert filters[ImageKind.DATA] == {"magnification": "nearest", "minification": True}
