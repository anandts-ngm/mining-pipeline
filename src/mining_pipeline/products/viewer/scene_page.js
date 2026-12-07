// scene_page.js is generated from scene_page.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The page's start-up: the scene drawn with WebGL, the layer panel, the legend, the toolbar and
   its tools. It runs last, after the scripts that define SceneI18n, SceneTools, SceneInspection,
   SceneCamera, SceneTransparency, SceneShading, SceneMinimap, SceneToolbar, ScenePanels,
   SceneDrillLogs, SceneAssets and SceneSite. */
(function () {
    // The text of the page's data element ``id`` and of the elements continuing it: the page cuts
    // its data into parts, in page order, so its load bar can count them (scene_browser.render_scene_html).
    function embedded(id) { return [document.getElementById(id), ...document.querySelectorAll(`script[data-continues="${id}"]`)].map(part => part.textContent).join(''); }
    const S = JSON.parse(embedded('scene'));
    const drillLogData = JSON.parse(embedded('drill-log-data'));
    const drillStyle = JSON.parse(document.getElementById('drillhole-style').textContent);
    const localHole = S.coordinate_mode === 'local_hole';
    const ipOnly = S.method === 'ip';
    SceneI18n.configure(S);
    const say = SceneI18n.t, format = SceneI18n.format, letter = SceneI18n.letter;
    function nameThePage() { document.documentElement.lang = SceneI18n.language; document.title = say(localHole ? 'Illustrative local hole log' : (S.title || (ipOnly ? 'DC/IP inversion 3-D scene' : 'Magnetic inversion 3-D scene'))); }
    nameThePage();
    // Where its address asks three.js to draw the view (SceneEngine), three.js takes the page's canvas
    // with the WebGL 2 context it asks for (SceneThree.context); a browser that gives none draws with
    // the page's own WebGL. Under three.js the page makes none of its own WebGL, no context, program
    // or buffer, and builds no geometry to draw: three.js reads each layer's geometry itself as it
    // first draws it, so the page's start-up reads it once.
    const canvas = document.getElementById('c');
    const threeContext = SceneEngine.chosen() === 'three' ? SceneThree.context(canvas) : null;
    const engineName = threeContext ? 'three' : 'webgl', ownGL = !threeContext;
    // What only the page's own WebGL drawing reads (draw's own branch and what it calls, which
    // three.js never reaches) is made under the page's own WebGL alone. Under three.js it is never
    // made, and the page's code that three.js runs never reads it.
    function ownWebGL(make) { return ownGL ? make() : undefined; }
    const ownContext = ownGL ? canvas.getContext('webgl', { antialias: true, powerPreference: 'high-performance' }) : null;
    let inspector = null, sceneRevision = 0;
    // Without WebGL the page stops here, before anything uses the context.
    if (ownGL && !ownContext) {
        document.getElementById('warn').hidden = false;
        document.getElementById('warn').textContent = say('WebGL is not available in this viewer.');
        return;
    }
    // Under three.js ``gl`` holds WebGL's constants alone (the interface's own), which the page's
    // reading of its layers names (an index's type), and no context.
    const gl = ownContext ?? WebGLRenderingContext;
    let contextLost = false, applyingRestoredState = false, switchingArea = false, textureGeneration = 0;
    // A page reloaded after a lost graphics context finds its state under its address without the
    // part after # (which follows the view as a link to it, SceneLink).
    const restoreKey = 'mining-pipeline.scene.restore:' + window.location.href.split('#')[0];
    let restoredState = null;
    // Told after each frame, so the page's address follows the view (SceneLink); set once the
    // link has been read.
    let linkChanged = null;
    try {
        const saved = sessionStorage.getItem(restoreKey);
        sessionStorage.removeItem(restoreKey);
        if (saved) {
            const state = JSON.parse(saved);
            if (state.run_id === S.run_id && state.project === S.project)
                restoredState = state;
        }
    }
    catch { }
    function b64bytes(s) { const b = atob(s); const u = new Uint8Array(b.length); for (let i = 0; i < b.length; i++)
        u[i] = b.charCodeAt(i); return u; }
    function b64f(s) { return new Float32Array(b64bytes(s).buffer); }
    // A mesh's triangle indices: uint32, or (face_encoding delta_varint, model_surfaces.pack_indices)
    // each the zigzagged change from the index before as an LEB128 varint, seven bits a byte, low
    // bits first, the high bit set on every byte but a number's last.
    function meshFaces(record) {
        const bytes = b64bytes(record.faces);
        if (record.face_encoding !== 'delta_varint')
            return new Uint32Array(bytes.buffer);
        const out = new Uint32Array(bytes.length);
        let count = 0, index = 0, value = 0, shift = 0;
        for (const byte of bytes) {
            value += (byte & 0x7f) * 2 ** shift;
            shift += 7;
            if (byte < 0x80) {
                index += value % 2 ? -(value + 1) / 2 : value / 2;
                out[count++] = index;
                value = 0;
                shift = 0;
            }
        }
        return out.slice(0, count);
    }
    const O = S.origin;
    const B = S.bounds;
    const span = S.view_span_m || Math.max(B.emax - B.emin, B.nmax - B.nmin, 1);
    // Turning keeps the camera above the terrain (groundUnder), wherever the terrain grid reaches.
    const camera = SceneCamera.create(span, (x, y) => groundUnder(x, y));
    const cameraActions = [];
    for (const method of ['rotate', 'pan', 'zoom', 'reset']) {
        const operation = camera[method];
        camera[method] = (...args) => { if (method === 'reset')
            cameraActions.length = 0;
        else
            cameraActions.push([method, args]); return operation(...args); };
    }
    // The ground opacity control is the opacity of the whole ground, its image and the grey relief
    // where the image has no pixel alike: at 1, where the page opens, the ground is opaque wherever
    // nothing lies beneath it; lower, it is drawn see-through at that opacity; at 0 it is not drawn,
    // so what lies beneath it shows whole. Over what lies beneath the ground the ground is
    // see-through at every opacity: it is drawn there at the view's ground opacity over solids times
    // the ground opacity (groundOverSolids).
    let vexag = 1.0, groundOpacity = 1.0, bodyAlpha = 1.0;
    const visible = {};
    const groundOverSolids = S.ground_opacity_over_solids ?? 0.4;
    // A ground image opens unlit, in its legend's own colours; shading it by the terrain's relief
    // darkens a slope turned from the light by up to 55 %, so a cell no longer reads on its legend.
    let shadeDrapes = false;
    /** A legend swatch's CSS background: the colour, striped in a darker shade for a striped shell
        and dotted in it for a magnetic shell's part beyond its depth of investigation. */
    function swatchBackground(c, striped, dotted = false) {
        const rgb = `rgb(${c[0]},${c[1]},${c[2]})`, dark = `rgb(${Math.round(c[0] * 0.55)},${Math.round(c[1] * 0.55)},${Math.round(c[2] * 0.55)})`;
        const base = striped ? `repeating-linear-gradient(135deg,${rgb} 0 3px,${dark} 3px 5px)` : rgb;
        return dotted ? `radial-gradient(circle,${dark} 0 1.4px,transparent 1.8px) 0 0/5px 5px,${base}` : base;
    }
    // Every drill hole is named when the page opens, the historical ones as the holes of 2026; the
    // label placer leaves out a name that finds no room (SceneLabels.place).
    let showGround = true, showDepths = false, showBoundary = true, labelHistorical = true;
    let showOutlines = false;
    // A deposit body is filled in the colour of the quantity it was found in (its record's colour,
    // color_ramps.BODY_FILL_COLOURS), so its hue says what was measured, as a shell's does; its
    // leading deposit model's colour is the dot on its label and in the legend and the layer tree.
    // This switch, under Display and off when the page opens, fills it in that model's colour
    // instead.
    let colourByModel = false;
    // A magnetic model's solids stop at its depth of investigation, below which the readings
    // constrain the model too weakly to draw a body (the owner's decision of 4 December 2026). Its
    // shells' parts beyond it, where the model still holds their level, are drawn only while this
    // switch (under Geophysics) is on, and it is off when the page opens. They are drawn solid in
    // their shell's colour, as everything is, and dotted in a darker shade (STIPPLE_GLSL), so they
    // are told apart from the plain solids above them: a geological map dots a contact where it can
    // only infer it beneath cover.
    let showBeyond = false;
    // The dots stand on whichever of the planes of east and north, north and up or east and up a
    // face turns most towards, so a face of any slope carries them. As the dotted outlines' do
    // (DOTTED_GLSL), their centres are fixed in the world, a whole power of two metres apart that
    // keeps them between STIPPLE_PX and twice that many pixels apart on the screen, and every other
    // dot fades out as the camera draws back towards the next power of two; each dot is
    // STIPPLE_DOT_PX pixels in radius. stipple.x is 1 while a part beyond is drawn, stipple.y the
    // metres a pixel spans a metre from the eye, stipple.z the vertical exaggeration (so the dots on
    // a steep face stay round) and stipple.w STIPPLE_PX.
    const STIPPLE_PX = 7, STIPPLE_DOT_PX = 2;
    const STIPPLE_GLSL = `uniform vec4 stipple;uniform vec3 east;uniform vec3 north;
float stippled(vec3 n){vec3 a=abs(vec3(dot(n,east),dot(n,north),dot(n,up))),e=vec3(wp.xy,wp.z*stipple.z);vec2 s=a.z>=max(a.x,a.y)?e.xy:a.x>=a.y?e.yz:e.xz;
 float px=max(vd*stipple.y,1e-6),level=log2(px*stipple.w),top=ceil(level),period=exp2(top);vec2 k=floor(s/period+.5);
 if(length(s-k*period)>${STIPPLE_DOT_PX.toFixed(1)}*px)return 0.;return mod(k.x,2.)+mod(k.y,2.)>.5?smoothstep(0.,.3,top-level):1.;}`;
    function shown(p, i) {
        if (!visible[p.body])
            return false;
        if (selected >= 0)
            return selected === i;
        return p.major;
    }
    // A ground image takes its coordinates from where each point lies in the image's extent (box:
    // west, south, east and north, scene-relative), so every image can lie on the one ground mesh;
    // the fragment shader leaves out what lies beyond the extent and scales the rest by the share of
    // its texture the image fills (pad). Every other mesh has box and pad zero and keeps its own.
    // Textures hold colours multiplied by their opacity, which the fragment shader divides out.
    // The ground is the terrain wherever the terrain is drawn: where its image has no pixel, beyond
    // the image's extent or where it is clear (a satellite scene masked to the licence, a map's
    // blank cells), and all over where no image is chosen, the terrain shows in GROUND_RELIEF, a
    // neutral earth grey, lit from the north-west at 45 degrees as a hillshade is (GROUND_SUN), down
    // to GROUND_SHADOW of it on a slope turned away. Without it the ground had holes wherever its
    // image had, and the view's background showed through them as black bands across the licence.
    // The image lies over that relief in its own colours; the ground opacity fades both alike.
    const GROUND_RELIEF = [0.56, 0.54, 0.5], GROUND_SHADOW = 0.3, GROUND_SUN = [-0.5, 0.5, Math.SQRT1_2];
    // A dotted line (an outline layer's line_style) is a ribbon whose uv.y is the distance along it in
    // metres. Its dots keep their size on the screen however near or far: each is dots.x pixels long
    // at the metres a pixel spans there (dots.z, the metres per pixel a metre from the eye, times the
    // distance). Their centres are fixed on the ground, every period metres along the line, the period
    // the power of two of metres that spaces them between dots.y and twice dots.y pixels, so the dots
    // do not crawl along the line as the camera turns or moves. As the camera draws back and the
    // spacing comes within 23 % of dots.y pixels, every other dot fades out, leaving the dots of
    // the next period up, which are those of this period with an even count; drawing in, they fade in
    // again.
    const DOTTED_GLSL = `float dotted(float s){float px=max(vd*dots.z,1e-6),level=log2(px*dots.y),top=ceil(level),period=exp2(top),k=floor(s/period+.5);
 if(abs(s-k*period)>.5*dots.x*px)return 0.;return mod(k,2.)>.5?smoothstep(0.,.3,top-level):1.;}`;
    // A deposit-hypothesis body glows (glow.x, its strength) in one white whatever its colour
    // (GLOW_RGB, color_ramps.DEPOSIT_GLOW_COLOUR), so the glow says only how strong its evidence is:
    // lit and shaded as every body is, so its shape reads and it does not lie flat over the scene
    // like a sticker, and whiter toward its silhouette, the more so the stronger it glows, where a
    // surface turns from the eye (toward, the cosine between its normal and the line of sight; glow.z
    // turns the normals out where a body's faces wind the other way). Its halo (glow.y 1) is the body
    // again, pushed out along its normals by HALO_PX pixels (inflate) and added to the picture in the
    // same white, its front faces only: a band of light round the body, as bright as its glow up to
    // HALO_ALPHA, soft at its outer edge (haloFade).
    const GLOW_RGB = [1, 1, 1];
    const GLOW_VEC = `vec3(${GLOW_RGB.map(v => v.toFixed(3)).join(',')})`;
    // The halo's width on the screen, how much of its white it adds at its strongest, and over how
    // many pixels inward from its outer edge it comes to that.
    const HALO_PX = 16, HALO_ALPHA = 0.7, HALO_FADE_PX = 12;
    // How much of its white a halo adds at a point: none at the halo's own silhouette, all of it
    // HALO_FADE_PX pixels inside, whatever the body's size on the screen. The distance from that
    // silhouette is read from the cosine between the halo's surface and the line of sight (toward):
    // near a silhouette the cosine grows as the square root of the distance, so the distance is the
    // cosine over twice its change per pixel (its screen-space derivatives). A halo faded by the
    // cosine alone grows faint round a body large on the screen, whose ring lies where its cosine is
    // small: round a sphere 200 pixels across, a ring 12 pixels wide faded by the cosine to the power
    // 1.2 adds at most two fifths of its white, at the body's edge. A device without derivatives fades by
    // the cosine, at the rate of a body a hundred pixels across.
    function haloFadeGlsl(derivatives) {
        return derivatives
            ? `float haloFade(float toward){float slope=length(vec2(dFdx(toward),dFdy(toward)));return smoothstep(0.,${HALO_FADE_PX.toFixed(1)},.5*toward/max(slope,1e-5));}`
            : 'float haloFade(float toward){return smoothstep(0.,.55,toward);}';
    }
    const GLOW_GLSL = `if(glow.x>0.){float toward=dot(normalize(vn),normalize(-vpos))*glow.z;
 if(glow.y>0.){if(toward<=0.)discard;a=clamp(alpha*glow.x*haloFade(toward),0.,1.);rgb=${GLOW_VEC};}
 else rgb=mix(rgb,${GLOW_VEC},glow.x*pow(1.-abs(toward),2.));}`;
    // A sample marker (marker.x its layer's smallest circumradius in metres, 0 for any other mesh)
    // carries its offset from its own centre as its normal, so its length is the marker's circumradius
    // and the marker's ground point lies a third of it below the centre. Far off, the marker grows
    // about that ground point until the layer's smallest marker is marker.y pixels across, every
    // marker of the layer by the same factor so a marker above its fence stays the larger; close up
    // it is drawn at its own size. At its own size a marker is a pixel or less in a licence-wide view.
    const MARKER_GLSL = `uniform vec2 marker;vec3 markerPlace(vec3 q,vec3 n,float ve){if(marker.x<=0.)return q;float r=length(n);vec3 b=q-vec3(n.x,n.y,(n.z+r/3.)*ve);
 return b+(q-b)*max(1.,.5*marker.y*max(length(eye-b),1e-6)*pxm/marker.x);}`;
    // The ground is not drawn over a trench, so its channel shows open (trenchCut). Each trench
    // shown lays its footprint's legs, each a centre-line from a to b and half the trench's width,
    // in cutSegs, one leg a row of five numbers (a.x, a.y, b.x, b.y and the half width, each in
    // centimetres from the grid's corner cutGrid.xy, held in a texel's red, green and blue as one
    // 24-bit whole number, so no float texture is needed). The grid of cutGrid.z-metre cells over
    // the legs (cutCells, cutSize.xy cells) holds in each cell where its legs' numbers start in
    // cutList and how many there are, so a ground fragment tests only the legs near it. A leg is a
    // rectangle with square ends; a fragment inside one is left out. At most CUT_LEGS legs reach a
    // cell; cutGrid.w is 0 where no trench is shown.
    const CUT_LEGS = 64;
    // The cut reads its textures at their one level (cutTexel: texture2DLodEXT at level 0) where
    // the device has EXT_shader_texture_lod. Read with texture2D inside the loop over the legs, a
    // texel needs the screen derivatives of its coordinates, which a loop that may stop early cannot
    // give, so Direct3D's shader compiler (under ANGLE, as Chrome and Edge draw on Windows) unrolls
    // the loop and every ground fragment reads every leg's texels: on the Intel UHD of the owner's
    // laptop that was two thirds of a frame at Zuun (65 ms, 23 ms with level 0). The textures are
    // nearest-filtered with one level, so either read gives the same texel and the same picture.
    const CUT_LOD = ownGL && !!gl.getExtension('EXT_shader_texture_lod');
    // Screen-space derivatives, which the halo's fade (haloFadeGlsl) and a surface drawn from its
    // values (SceneValueDrape) take; asking for the extension enables it.
    const DERIVATIVES = ownGL && !!gl.getExtension('OES_standard_derivatives');
    const CUT_READ = CUT_LOD ? '#extension GL_EXT_shader_texture_lod : enable\n#define cutTexel(t,p) texture2DLodEXT(t,p,0.)\n' : '#define cutTexel(t,p) texture2D(t,p)\n';
    const TRENCH_CUT_GLSL = `uniform sampler2D cutCells;uniform sampler2D cutList;uniform sampler2D cutSegs;uniform vec4 cutGrid;uniform vec4 cutSize;uniform float cutRows;
float cutNumber(vec4 t){t=floor(t*255.+.5);return t.r*65536.+t.g*256.+t.b;}
bool inCut(vec2 w){if(cutGrid.w<.5)return false;vec2 c=floor((w-cutGrid.xy)/cutGrid.z);
 if(c.x<0.||c.y<0.||c.x>=cutSize.x||c.y>=cutSize.y)return false;
 vec4 cell=cutTexel(cutCells,(c+.5)/cutSize.xy);float count=floor(cell.a*255.+.5),first=cutNumber(cell);
 for(int k=0;k<${CUT_LEGS};k++){if(float(k)>=count)break;float i=first+float(k);
  float s=cutNumber(cutTexel(cutList,(vec2(mod(i,cutSize.z),floor(i/cutSize.z))+.5)/cutSize.zw)),row=(s+.5)/cutRows;
  vec2 a=vec2(cutNumber(cutTexel(cutSegs,vec2(.1,row))),cutNumber(cutTexel(cutSegs,vec2(.3,row))))/100.+cutGrid.xy;
  vec2 b=vec2(cutNumber(cutTexel(cutSegs,vec2(.5,row))),cutNumber(cutTexel(cutSegs,vec2(.7,row))))/100.+cutGrid.xy;
  float h=cutNumber(cutTexel(cutSegs,vec2(.9,row)))/100.;vec2 ab=b-a;float l2=dot(ab,ab),t=l2>0.?dot(w-a,ab)/l2:0.;
  if(t<0.||t>1.)continue;vec2 d=w-(a+ab*t);if(dot(d,d)<=h*h)return true;}
 return false;}`;
    const vsrc = `attribute vec3 p;attribute vec3 nrm;attribute vec2 uv;uniform mat4 mvp;uniform mat4 mv;uniform mat3 nm;uniform float vex;uniform vec3 org;uniform vec4 box;varying vec3 vn;varying vec2 vuv;varying float vz;varying vec3 wp;varying float vd;varying vec3 vpos;uniform float inflate;${SceneDrillLogs.GLSL}${MARKER_GLSL}
void main(){vec3 q=markerPlace(drillPlace(vec3(p.x-org.x,p.y-org.y,(p.z-org.z)*vex),nrm,uv,vex),nrm,vex);if(inflate!=0.)q+=normalize(vec3(nrm.x,nrm.y,nrm.z/vex))*inflate*length(eye-q)*pxm;wp=vec3(q.x,q.y,q.z/vex);gl_Position=mvp*vec4(q,1.0);vpos=(mv*vec4(q,1.0)).xyz;vd=length(vpos);vn=nm*vec3(nrm.x,nrm.y,nrm.z/vex);vuv=box.z>box.x?vec2((q.x-box.x)/(box.z-box.x),1.0-(q.y-box.y)/(box.w-box.y)):uv;vz=p.z;}`;
    const fsrc = ownWebGL(() => `${SceneValueDrape.extension(gl) || (DERIVATIVES ? '#extension GL_OES_standard_derivatives : enable\n' : '')}${CUT_READ}#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
uniform vec2 pad;uniform vec4 col;uniform sampler2D tex;uniform int useTex;uniform int ground;uniform vec3 sun;uniform int unlit;uniform int lit;uniform vec3 up;uniform int transparencyPass;uniform float alpha;uniform int rim;uniform int hatch;uniform vec3 halo;uniform vec3 hatchCol;uniform int stripes;uniform vec3 dots;uniform vec3 glow;varying vec3 vpos;varying float vd;varying vec3 vn;varying vec2 vuv;varying vec3 wp;varying float vf;varying float vh;${SceneTools.CLIP_GLSL}${SceneShading.GLSL}${DOTTED_GLSL}${TRENCH_CUT_GLSL}${SceneValueDrape.glsl(gl)}${STIPPLE_GLSL}${haloFadeGlsl(DERIVATIVES)}
void main(){if(clipped(wp)||(ground!=0&&inCut(wp.xy)))discard;vec3 L=normalize(vec3(0.4,0.3,0.85));float d=abs(dot(normalize(vn),L));vec4 c=col;if(useTex==1){bool outside=pad.x>0.&&(vuv.x<0.||vuv.x>1.||vuv.y<0.||vuv.y>1.);c=texture2D(tex,pad.x>0.?vuv*pad:vuv);if(c.a>0.)c.rgb/=c.a;if(outside){if(ground>0)c=vec4(0.);else discard;}}
 if(ground!=0&&vdOn==1)c=valueDrape(c,vuv,wp);
 if(ground==2||ground==-2)c.a=c.a<0.5?0.:1.;if(ground>0){vec3 relief=vec3(${GROUND_RELIEF.join(',')});if(unlit==1)relief*=${GROUND_SHADOW}+${1 - GROUND_SHADOW}*max(dot(normalize(vn),sun),0.);c=vec4(mix(relief,c.rgb,c.a),1.);}float a=clamp(alpha*c.a,0.,1.);if(dots.z>0.)a*=dotted(vuv.y);if(a<=0.)discard;vec3 rgb=unlit==1?c.rgb:c.rgb*(0.45+0.55*d);if(unlit!=1&&lit==1){vec3 m=normalize(vn);if(m.z<0.)m=-m;rgb=shaded(c.rgb,m,up);}${GLOW_GLSL}if(stripes==1&&fract((wp.x+wp.y+wp.z)/18.)<0.35)rgb*=0.55;if(stipple.x>0.)rgb*=mix(1.,.55,stippled(normalize(vn)));if(hatch==1&&fract(vh*1.5)<0.45)rgb=hatchCol;if(rim==1)rgb=mix(halo,rgb,smoothstep(0.18,0.45,vf));if(transparencyPass==1){gl_FragColor=vec4(rgb*a,a);}else if(transparencyPass==2){gl_FragColor=vec4(a);}else{gl_FragColor=vec4(rgb,transparencyPass==3?1.:a);}}`);
    function shader(t, s) { const sh = gl.createShader(t); gl.shaderSource(sh, s); gl.compileShader(sh); return sh; }
    const prog = ownWebGL(() => { const made = gl.createProgram(); gl.attachShader(made, shader(gl.VERTEX_SHADER, vsrc)); gl.attachShader(made, shader(gl.FRAGMENT_SHADER, fsrc)); gl.linkProgram(made); gl.useProgram(made); return made; });
    const transparency = ownWebGL(() => SceneTransparency.create(gl)), transparencyPass = ownWebGL(() => gl.getUniformLocation(prog, 'transparencyPass'));
    const occlusion = ownWebGL(() => SceneOcclusion.create(gl, transparency));
    const CLIP = ownWebGL(() => SceneTools.clipLocations(gl, prog));
    let clip = { mode: 0 };
    const A = ownWebGL(() => ({ p: gl.getAttribLocation(prog, 'p'), n: gl.getAttribLocation(prog, 'nrm'), uv: gl.getAttribLocation(prog, 'uv') }));
    const OUTLINES = ownWebGL(() => SceneShading.outlines(gl)), backdrop = ownWebGL(() => SceneShading.backdrop(gl));
    if (ownGL)
        gl.useProgram(prog);
    const U = ownWebGL(() => ({ mvp: gl.getUniformLocation(prog, 'mvp'), mv: gl.getUniformLocation(prog, 'mv'), nm: gl.getUniformLocation(prog, 'nm'), vex: gl.getUniformLocation(prog, 'vex'), org: gl.getUniformLocation(prog, 'org'), col: gl.getUniformLocation(prog, 'col'), tex: gl.getUniformLocation(prog, 'tex'), useTex: gl.getUniformLocation(prog, 'useTex'), unlit: gl.getUniformLocation(prog, 'unlit'), lit: gl.getUniformLocation(prog, 'lit'), up: gl.getUniformLocation(prog, 'up'), alpha: gl.getUniformLocation(prog, 'alpha'), rim: gl.getUniformLocation(prog, 'rim'), hatch: gl.getUniformLocation(prog, 'hatch'), halo: gl.getUniformLocation(prog, 'halo'), hatchCol: gl.getUniformLocation(prog, 'hatchCol'), stripes: gl.getUniformLocation(prog, 'stripes'), box: gl.getUniformLocation(prog, 'box'), pad: gl.getUniformLocation(prog, 'pad'), ground: gl.getUniformLocation(prog, 'ground'), sun: gl.getUniformLocation(prog, 'sun'), dots: gl.getUniformLocation(prog, 'dots'), glow: gl.getUniformLocation(prog, 'glow'), inflate: gl.getUniformLocation(prog, 'inflate'), marker: gl.getUniformLocation(prog, 'marker'), stipple: gl.getUniformLocation(prog, 'stipple'), east: gl.getUniformLocation(prog, 'east'), north: gl.getUniformLocation(prog, 'north') }));
    const DRILL = ownWebGL(() => SceneDrillLogs.drillLocations(gl, prog));
    // The surfaces the ground draws from their values, with their contours (scene_value_drape.ts):
    // what the page knows of them under either engine, and their textures on its own WebGL.
    const valueDrape = SceneValueDrape.create({ draw: () => draw(), refresh: () => updateLegend(), listOf: i => drapeList(i), shown: () => groundOpacity > 0 ? surfaceIndex : -1, supported: ownGL ? SceneValueDrape.capable(gl) : true });
    const valueDrapeGL = ownGL ? SceneValueDrape.webgl(gl, prog, valueDrape) : null;
    const CUT = ownWebGL(() => ({ cells: gl.getUniformLocation(prog, 'cutCells'), list: gl.getUniformLocation(prog, 'cutList'), segs: gl.getUniformLocation(prog, 'cutSegs'), grid: gl.getUniformLocation(prog, 'cutGrid'), size: gl.getUniformLocation(prog, 'cutSize'), rows: gl.getUniformLocation(prog, 'cutRows') }));
    function localPositions(arr) { const out = new Float32Array(arr.length); for (let i = 0; i < arr.length; i++)
        out[i] = arr[i] - O[i % 3]; return out; }
    function positionBuffer(arr) { return ownGL ? buf(localPositions(arr)) : null; }
    // Lines of the view's frame (the ground grid, the RL post, the floor, the droppers, the MVI
    // arrows), in pairs of points: their buffer on the page's own WebGL, their points under three.js.
    function lineSet(arr) { return { vb: positionBuffer(arr), count: arr.length / 3, points: ownGL ? null : arr }; }
    // The frame lines' colours and opacities, as either engine draws them.
    const FRAME_LINES = { grid: { colour: [0.55, 0.72, 0.88], alpha: 0.5 }, floor: { colour: [0.90, 0.72, 0.55], alpha: 0.35 },
        arrows: { colour: [0.10, 0.95, 1.0], alpha: 0.95 }, droppers: { colour: [1.0, 0.88, 0.54], alpha: 0.95 } };
    // A mesh's world positions: 16-bit steps within its bounding box (quantized_uint16, each axis's
    // step at most 5 cm, scientific_scene.encode_display_surface), or float32 offsets from a float64
    // origin (local_float32), or absolute float32 (views written before either).
    function surfaceVertices(record) {
        if (record.encoding === 'quantized_uint16') {
            const steps = new Uint16Array(b64bytes(record.vertices).buffer), out = new Float64Array(steps.length), o = record.quantization_origin_m, s = record.quantization_step_m;
            for (let i = 0; i < steps.length; i++)
                out[i] = o[i % 3] + steps[i] * s[i % 3];
            return out;
        }
        const local = b64f(record.vertices), out = new Float64Array(local.length), o = record.encoding === 'local_float32' ? record.render_origin_m : [0, 0, 0];
        for (let i = 0; i < local.length; i++)
            out[i] = local[i] + o[i % 3];
        return out;
    }
    function buf(arr, target) { if (!ownGL)
        return null; const b = gl.createBuffer(); gl.bindBuffer(target || gl.ARRAY_BUFFER, b); gl.bufferData(target || gl.ARRAY_BUFFER, arr, gl.STATIC_DRAW); return b; }
    function normals(v, f) { const n = new Float32Array(v.length); for (let i = 0; i < f.length; i += 3) {
        const a = f[i] * 3, b = f[i + 1] * 3, c = f[i + 2] * 3;
        const ux = v[b] - v[a], uy = v[b + 1] - v[a + 1], uz = v[b + 2] - v[a + 2];
        const wx = v[c] - v[a], wy = v[c + 1] - v[a + 1], wz = v[c + 2] - v[a + 2];
        const nx = uy * wz - uz * wy, ny = uz * wx - ux * wz, nz = ux * wy - uy * wx;
        for (const k of [a, b, c]) {
            n[k] += nx;
            n[k + 1] += ny;
            n[k + 2] += nz;
        }
    } return n; }
    const meshes = [];
    // Geological model unit surfaces (GemPy): solid, toggled per unit.
    const geoMeshes = [];
    const geoVisible = [];
    // Under three.js, which reads a surface's geometry itself as it first draws it, a surface keeps
    // its name and colour, and its box is read the first time its row's zoom asks for it (layerPoints).
    (S.geology || []).forEach((gd, i) => {
        if (!ownGL) {
            geoMeshes.push({ name: gd.name, colour: gd.colour, bounds: null, vb: null, count: 0 });
            geoVisible[i] = gd.visible_default !== false;
            return;
        }
        const v = surfaceVertices(gd);
        const f = meshFaces(gd);
        const idx = new Uint16Array(f.length);
        let ok = v.length / 3 < 65536;
        for (let k = 0; k < f.length; k++)
            idx[k] = f[k];
        if (!ok) {
            gl.getExtension('OES_element_index_uint');
        }
        geoMeshes.push({ name: gd.name, colour: gd.colour, bounds: SceneInspection.vertexBounds(v), vb: positionBuffer(v), nb: buf(normals(v, f)), ib: buf(ok ? idx : f, gl.ELEMENT_ARRAY_BUFFER), count: f.length, type: ok ? gl.UNSIGNED_SHORT : gl.UNSIGNED_INT });
        geoVisible[i] = gd.visible_default !== false;
    });
    function surfaceMesh(r, v = surfaceVertices(r)) {
        const f = meshFaces(r), wide = v.length / 3 > 65535;
        if (wide)
            gl.getExtension('OES_element_index_uint');
        // A shell is shaded smooth over its contouring's stair of faces (SceneShading.smoothNormals);
        // its vertices are drawn where they are.
        return { vb: positionBuffer(v), nb: buf(SceneShading.smoothNormals(v, f)), ib: buf(wide ? f : new Uint16Array(f), gl.ELEMENT_ARRAY_BUFFER), count: f.length, type: wide ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT, cullBox: SceneInspection.vertexBounds(v) };
    }
    // Which way a closed surface's faces turn: 1 where the normals its faces give (normals) point
    // out of it, by the sign of the volume they enclose, -1 where they point in.
    function outwardSign(v, f) {
        let volume = 0;
        for (let k = 0; k < f.length; k += 3) {
            const a = f[k] * 3, b = f[k + 1] * 3, c = f[k + 2] * 3;
            volume += v[a] * (v[b + 1] * v[c + 2] - v[b + 2] * v[c + 1]) - v[a + 1] * (v[b] * v[c + 2] - v[b + 2] * v[c]) + v[a + 2] * (v[b] * v[c + 1] - v[b + 1] * v[c]);
        }
        return volume < 0 ? -1 : 1;
    }
    // A shell's buffers from its geometry: its surface and, where its model's depth of investigation
    // judged it, the solid inside it, drawn and picked in the shell's place. No part of a judged
    // shell beyond the depth of investigation is drawn as a body, since the data do not constrain
    // that ground; a magnetic shell's part there is drawn apart from it, dotted and only on demand
    // (showBeyond).
    function installBody(m, record) {
        const v = surfaceVertices(record), shell = surfaceMesh(record, v);
        Object.assign(m, shell, { bounds: SceneInspection.vertexBounds(v), uint: shell.type === gl.UNSIGNED_INT, full: shell, geometry: 'ready', outlineSource: record.doi_solid ?? record, outline: null });
        if (record.doi_solid) {
            m.solid = surfaceMesh(record.doi_solid);
            m.judged = true;
            Object.assign(m, m.solid);
        }
        if (record.beyond_doi && meshFaces(record.beyond_doi).length) {
            m.beyondSource = record.beyond_doi;
            m.beyondFull = surfaceMesh(record.beyond_doi);
            delete m.beyondLarge;
            Object.assign(m.beyond, m.beyondFull);
        }
        if (m.deposit) {
            const drawn = record.doi_solid ?? record;
            m.outward = outwardSign(localPositions(surfaceVertices(drawn)), meshFaces(drawn));
        }
    }
    // A shell that opens hidden may keep its geometry in a file beside the page (its record's
    // geometry) until it is first shown (ensureBody); until then it has no buffers and draws nothing.
    S.bodies.forEach((bd, i) => {
        const m = { name: bd.name, colour: bd.colour, deposit: !!bd.deposit, bounds: null, vb: null, nb: null, ib: null, count: 0, type: gl.UNSIGNED_SHORT, visible: true, uint: false, full: { vb: null, count: 0 }, beyond: { vb: null, nb: null, ib: null, count: 0, type: gl.UNSIGNED_SHORT, cullBox: null }, geometry: 'idle', stripes: bd.pattern === 'stripes', ...(bd.display_cell_m != null && bd.display_cell_m > 0 ? { cell: bd.display_cell_m } : {}) };
        if (!bd.geometry && ownGL)
            installBody(m, bd);
        meshes.push(m);
        visible[i] = bd.visible_default !== false && (!bd.planning_excluded || !!bd.shown_despite_exclusion);
    });
    // A shell's certain core and widest extent (its record's certainty) are no layers of their own.
    // Where a shell's model holds its sensitivity ensemble (its member_agreement) the reader chooses
    // the extent every such shell is drawn to: the shell itself, its certain core or its widest
    // extent, one at a time, each solid (the owner's decision of 3 December 2026). visible[] is what
    // is drawn, shellOn[] whether such a shell is switched on whichever extent of it is drawn
    // (syncCertainty). An extent with no ground in a shell, a core no member agrees on, draws nothing
    // of it.
    const nodeIndex = new Map(S.bodies.map((bd, i) => [bd.node_id, i]));
    const certaintyOf = S.bodies.map(bd => bd.certainty_of != null ? nodeIndex.get(bd.certainty_of) ?? -1 : -1);
    const EXTENTS = { shell: 'The shell', core: 'Its certain core: every member draws it', widest: 'Its widest extent: any member draws it' };
    let shellExtent = 'shell';
    const ensemble = S.bodies.map((bd, i) => certaintyOf[i] < 0 && !!bd.member_agreement);
    const shellOn = {};
    ensemble.forEach((has, i) => { if (has)
        shellOn[i] = !!visible[i]; });
    // Whether a layer is switched on in the tree, and switching it, whichever extent of it is drawn.
    const isOn = (i) => ensemble[i] ? !!shellOn[i] : !!visible[i];
    function setShown(i, on) { if (ensemble[i])
        shellOn[i] = on;
    else
        visible[i] = on; syncCertainty(); }
    function syncCertainty() { S.bodies.forEach((bd, i) => { const shell = certaintyOf[i]; if (ensemble[i])
        visible[i] = !!shellOn[i] && shellExtent === 'shell';
    else if (shell >= 0)
        visible[i] = !!shellOn[shell] && bd.certainty === shellExtent; }); }
    const isCoincidence = (i) => S.bodies[i].quantity === 'coincidence';
    const isDeposit = (i) => !!S.bodies[i].deposit;
    // The levels of one quantity of one inversion are one choice (the owner's decision of 3 December
    // 2026): the scene opens one of them (licence_scene.open_shells) and ticking one hides the others,
    // so each quantity is drawn at one level at a time, solid. A body a deposit-hypotheses run ranked,
    // a coincidence volume and a certain core or widest extent are no level of a quantity.
    const levelKey = S.bodies.map((bd, i) => isDeposit(i) || isCoincidence(i) || certaintyOf[i] >= 0 ? '' : `${bd.scope || ''}\n${String(bd.quantity || '').toLowerCase()}`);
    const levelSiblings = (i) => levelKey[i] ? S.bodies.map((_, j) => j).filter(j => j !== i && levelKey[j] === levelKey[i]) : [];
    // The evidence row of the bodies that do not glow, their factor below 3.
    const EVIDENCE_NONE = 'below 3: no glow, see-through';
    // How strongly a deposit-hypothesis body glows, by the band its leading deposit model's Bayes
    // factor against barren ground falls in whatever its run ranks first (scene_deposits.GLOW_RULE,
    // deposit_bands.glow_band, after Kass and Raftery, 1995): faint for positive evidence, bright for
    // strong, brightest for very strong. Below 3 a body is drawn matte, as a shell is. A page written
    // before 30 November 2026 records no glow band, and glows by its evidence, barren ground first
    // not at all.
    const GLOW = { positive: 0.35, strong: 0.7, 'very strong': 1 };
    function glowOf(i) { const deposit = S.bodies[i].deposit; return deposit && !ghostBody(i) ? GLOW[deposit.glow ?? deposit.evidence ?? ''] ?? 0 : 0; }
    // A body whose run ranks barren ground above every deposit model is drawn as every other body
    // is, solid where it glows and see-through where it does not: its label says barren ground is
    // first.
    const barrenFirst = (i) => { const d = S.bodies[i].deposit; return !!d && (d.barren_first ?? d.evidence === 'barren'); };
    // A deposit body's leading deposit model's colour, null on a page written before the bodies were
    // filled by their quantity (7 December 2026), whose bodies are filled in it already.
    function modelColour(i) { const hex = S.bodies[i].deposit?.model_colour; return hex && /^#[0-9a-f]{6}$/i.test(hex) ? [1, 3, 5].map(k => parseInt(hex.slice(k, k + 2), 16) / 255) : null; }
    // A deposit body's fill: its quantity's colour, or its model's while the reader asks for it.
    function depositFill(i) { return colourByModel && modelColour(i) || S.bodies[i].colour; }
    // A hole's stretch inside a body takes the body's fill too. The page's own drawing reads it from
    // the body each frame, but three.js holds each stretch's colour array as its shader's value, so
    // the array is refilled in place rather than replaced.
    function recolourDeposits() {
        meshes.forEach((m, i) => { if (S.bodies[i].deposit)
            m.colour = depositFill(i); });
        for (const x of crossings)
            if (x.mesh)
                x.mesh.colour.splice(0, 3, ...depositFill(x.body));
    }
    const FILL_NAMES = SceneInspection.FILL_NAMES;
    // Nothing is drawn see-through but by the reader's choice (the owner's decision of 3 December
    // 2026), save a deposit body that does not glow: the shells take the shell opacity, the ground
    // the ground opacity, and isolating a layer ghosts the others. A coincidence volume and a
    // glowing deposit body are solid whatever the shell opacity, so lowering it shows them inside
    // the shells around them. A deposit body that does not glow, its evidence too weak to call a
    // target, is drawn at DEPOSIT_SEE_ALPHA whatever the shell opacity (the owner's choice of 7
    // December 2026, which partly reverses that decision), so the holes, sections and bodies
    // inside it show and the solid bodies are the ones the eye goes to.
    const DEPOSIT_SEE_ALPHA = 0.45;
    // The stencil bits of a frame (draw).
    const MARKED = 1, HALO = 2, GLOWING = 4;
    // Shells of one inversion share faces: every solid of a model is cut where its resolved ground
    // ends by the same depth of investigation and ground, its chargeable classes are its
    // chargeable-threshold solid split in two, and a percentile level and a fixed one can lie a few
    // centimetres apart; a deposit-hypothesis body lies almost on its inversion's shells. Drawn at one
    // depth, such faces took their colours pixel by pixel from whichever won the depth test, a speckle
    // that changed as the camera moved (z-fighting). The shells of an inversion are ranked
    // (BODY_RANK): a higher level over a lower, a chargeable class over the threshold solid it
    // splits, a certain core over its shell and the shell over its widest extent, and every shell over
    // a deposit-hypothesis body (rank 0), which its shells, at a lowered shell opacity, tint alike
    // everywhere; the ground drawn over what lies beneath it ranks above them all (GROUND_RANK), so a
    // body whose top lies on the ground is tinted alike. Each body is drawn a little farther from the camera by how
    // far it ranks below the ground (glPolygonOffset, so a face moves in depth only, by a few steps of
    // the depth buffer, never on the screen). Pushed back rather than pulled forward, no body covers
    // the lines drawn over it: its outline, the holes and the lines on the ground.
    const CLASS_QUANTITIES = new Set(['chargeable_conductive', 'chargeable_resistive']);
    const CERTAINTY_ORDER = { widest: 0, core: 2 };
    const BODY_RANK = (() => {
        const rank = S.bodies.map(() => 0), scopes = new Map();
        S.bodies.forEach((bd, i) => { if (bd.deposit)
            return; const scope = bd.scope || ''; if (!scopes.has(scope))
            scopes.set(scope, []); scopes.get(scope).push(i); });
        const key = (i) => {
            const bd = S.bodies[i], quantity = String(bd.quantity || '');
            return [CLASS_QUANTITIES.has(quantity) ? 1 : 0, quantity, Number.isFinite(Number(bd.level)) ? Number(bd.level) : 0, CERTAINTY_ORDER[bd.certainty || ''] ?? 1];
        };
        scopes.forEach(members => { members.map(i => ({ i, k: key(i) })).sort((a, b) => a.k[0] - b.k[0] || (a.k[1] < b.k[1] ? -1 : a.k[1] > b.k[1] ? 1 : 0) || a.k[2] - b.k[2] || a.k[3] - b.k[3] || a.i - b.i).forEach(({ i }, k) => { rank[i] = k + 1; }); });
        return rank;
    })();
    const GROUND_RANK = Math.max(0, ...BODY_RANK) + 1;
    // Draws what follows ``steps`` steps farther from the camera (none at 0): the depth slope's
    // share covers a face seen at a slant, the constant one a face seen square on.
    function behind(steps) { if (steps > 0) {
        gl.enable(gl.POLYGON_OFFSET_FILL);
        gl.polygonOffset(steps, steps);
    }
    else
        gl.disable(gl.POLYGON_OFFSET_FILL); }
    // A shell's opacity: the shells' opacity under Display times its own, which its row in the
    // tree sets (layerAlpha); deposit bodies and coincidences are drawn as they always are whatever
    // either is.
    const layerAlpha = {};
    function bodyOpacity(i) { return isCoincidence(i) ? 1 : isDeposit(i) ? (glowOf(i) > 0 ? 1 : DEPOSIT_SEE_ALPHA) : bodyAlpha * (layerAlpha[i] ?? 1); }
    // Isolating a shell (its certainty shells with it) or a geological surface draws every other
    // shell and surface shown as a faint ghost, GHOST_ALPHA opaque: in the see-through pass, after
    // the solid ones and writing no depth, so it never hides the one isolated, and never
    // picked. Drapes, sections, holes, outlines on the ground and labels stay as they are.
    const GHOST_ALPHA = 0.12;
    let isolated = null;
    const ownerOf = (i) => certaintyOf[i] >= 0 ? certaintyOf[i] : i;
    function ghostBody(i) { return !!isolated && !(isolated.kind === 'body' && ownerOf(i) === isolated.index); }
    function ghostGeology(i) { return !!isolated && !(isolated.kind === 'geology' && i === isolated.index); }
    function isolate(kind, index) { isolated = { kind, index: kind === 'body' ? ownerOf(index) : index }; isolationChanged(); }
    function showAll() { if (!isolated)
        return; isolated = null; isolationChanged(); }
    function isolationChanged() { renderIsolation(); updateLegend(); if (inspector)
        inspector.refresh(); draw(); }
    // Switching the isolated layer off ends the isolation, so nothing stays ghosted for it.
    function syncIsolation() { if (isolated && !(isolated.kind === 'body' ? isOn(isolated.index) : geoVisible[isolated.index])) {
        isolated = null;
        renderIsolation();
        updateLegend();
        if (inspector)
            inspector.refresh();
    } }
    function isolatedName() { if (!isolated)
        return ''; if (isolated.kind === 'geology')
        return geoMeshes[isolated.index].name; const bd = S.bodies[isolated.index]; return shellName(bd) + (scopeWhere(bd) ? ` · ${scopeWhere(bd)}` : ''); }
    function renderIsolation() {
        const bar = document.getElementById('isolation');
        bar.hidden = !isolated;
        hud.querySelectorAll('button[data-row-action="isolate"]').forEach(button => {
            const [kind, index] = (button.dataset.feature || '').split(':');
            button.setAttribute('aria-pressed', String(!!isolated && isolated.kind === (kind === 'body' ? 'body' : 'geology') && isolated.index === (kind === 'body' ? ownerOf(+index) : +index)));
        });
        if (!isolated) {
            bar.replaceChildren();
            return;
        }
        bar.innerHTML = `<span>${escapeHTML(format('Isolated: {0}', isolatedName()))}</span><button type="button" id="show-all">${escapeHTML(say('Show all'))}</button>`;
        document.getElementById('show-all').addEventListener('click', showAll);
    }
    // What a feature's details offer: to isolate a shell or surface, or, while one is, to show all.
    function isolationActions(key) {
        const [kind, index] = key.split(':'), i = +index;
        const target = kind === 'body' || kind === 'beyond' || kind === 'piece' ? { kind: 'body', index: ownerOf(i) } : kind === 'part' ? { kind: 'body', index: ownerOf(parts[i].body) } : kind === 'geology' ? { kind: 'geology', index: i } : null;
        if (target && !(isolated && isolated.kind === target.kind && isolated.index === target.index))
            return [{ label: 'Isolate', run: () => isolate(target.kind, target.index) }, ...(isolated ? [{ label: 'Show all', run: showAll }] : [])];
        return isolated ? [{ label: 'Show all', run: showAll }] : [];
    }
    // The layers shown whose geometry is still in its file are loaded once, the first time they are
    // shown, and stay on the graphics card as the layers drawn from the page do. A load that failed is
    // tried again once its layer has been switched off and on.
    function ensureBody(i) {
        const m = meshes[i], bd = S.bodies[i];
        if (!visible[i]) {
            if (m.geometry === 'error')
                m.geometry = 'idle';
            return;
        }
        if (m.geometry !== 'idle' || !bd.geometry || contextLost || !ownGL)
            return;
        const generation = textureGeneration;
        m.geometry = 'loading';
        SceneAssets.load(bd.geometry).then(geometry => { if (contextLost || generation !== textureGeneration)
            return; installBody(m, { ...bd, ...geometry }); syncPieces(); layerLoadStatus(); draw(); })
            .catch(() => { if (generation !== textureGeneration)
            return; m.geometry = 'error'; layerLoadStatus(); });
    }
    function layerLoadStatus() {
        const states = [...meshes.filter((_, i) => visible[i]), ...textured.filter(m => texturedVisible[m.toggle])].map(m => m.geometry);
        const text = states.includes('error') ? say('A layer switched on could not be loaded or verified. Switch it off and on to retry.') : states.includes('loading') ? say('Loading the layers switched on…') : '';
        const panel = document.getElementById('layer-status');
        if (panel && panel.textContent !== text)
            panel.textContent = text;
        markLoadingRows();
    }
    // Each row of the tree whose layer is switched on and still loading its geometry shows a spinner
    // after its name, and one whose layer could not be loaded shows its name in the danger colour
    // (data-load), as the status line at the tree's foot says for all of them together (the owner's
    // decision of 4 December 2026). This runs as the view is drawn, so the rows are looked at only
    // when some layer's state has changed (loadMarks), or once the tree is built again.
    let loadMarks = '';
    const loadState = (states) => states.includes('error') ? 'error' : states.includes('loading') ? 'loading' : '';
    function markLoadingRows() {
        const marks = [...meshes.map((m, i) => visible[i] ? loadState([m.geometry]) : ''), ...Object.keys(texturedToggles).map(t => texturedVisible[t] ? loadState(texturedToggles[t].map(k => textured[k].geometry)) : '')].join(',');
        if (marks === loadMarks)
            return;
        loadMarks = marks;
        hud.querySelectorAll('input[data-i],input[data-tx]').forEach(tick => {
            const row = tick.closest('.layer-row,.row');
            if (!row)
                return;
            const i = tick.dataset.i, toggle = tick.dataset.tx ?? '';
            const state = i != null ? (visible[+i] ? loadState([meshes[+i].geometry]) : '') : (texturedVisible[toggle] ? loadState((texturedToggles[toggle] || []).map(k => textured[k].geometry)) : '');
            if ((row.dataset.load || '') === state)
                return;
            if (state)
                row.dataset.load = state;
            else
                delete row.dataset.load;
            if (state === 'loading')
                row.setAttribute('aria-busy', 'true');
            else
                row.removeAttribute('aria-busy');
        });
    }
    const SZ = S.surface_elevation_m;
    // The ground. With a terrain grid every drape, outline and grid line follows the real
    // topography, so a body's depth below ground is what the eye measures; without one they fall
    // back to a single flat sheet at the median elevation, and the panel says so.
    const TER = S.terrain || null;
    const TZ = TER ? b64f(TER.z) : null;
    function terrainZ(x, y) {
        if (!TER)
            return SZ;
        const e = TER.extent;
        const fx = Math.max(0, Math.min(TER.nx - 1, (x - e[0]) / (e[2] - e[0]) * (TER.nx - 1)));
        const fy = Math.max(0, Math.min(TER.ny - 1, (y - e[1]) / (e[3] - e[1]) * (TER.ny - 1)));
        const x0 = Math.floor(fx), y0 = Math.floor(fy), x1 = Math.min(TER.nx - 1, x0 + 1), y1 = Math.min(TER.ny - 1, y0 + 1);
        const tx = fx - x0, ty = fy - y0;
        const z = (TZ[y0 * TER.nx + x0] * (1 - tx) + TZ[y0 * TER.nx + x1] * tx) * (1 - ty)
            + (TZ[y1 * TER.nx + x0] * (1 - tx) + TZ[y1 * TER.nx + x1] * tx) * ty;
        return isFinite(z) ? z : SZ;
    }
    // The terrain's height at a point as the camera works (scene-relative, displayed metres), or null
    // beyond the terrain grid, where no ground is drawn.
    function groundUnder(x, y) {
        if (!TER)
            return null;
        const e = TER.extent, east = x + O[0], north = y + O[1];
        if (east < e[0] || east > e[2] || north < e[1] || north > e[3])
            return null;
        return (terrainZ(east, north) - O[2]) * vexag;
    }
    // One terrain cell: the step anything drawn on the ground is densified to.
    const TSTEP = TER ? Math.max((TER.extent[2] - TER.extent[0]) / (TER.nx - 1), (TER.extent[3] - TER.extent[1]) / (TER.ny - 1)) : 0;
    // Every ground image lies on the terrain grid's own nodes, so it follows all the relief the grid
    // holds, and one vertex buffer serves every image. Without 32-bit indices a draw reaches only
    // 65,536 vertices, and the mesh then keeps every step-th node.
    // The ground mesh's grid: the nodes it keeps, where they lie and which of its cells are drawn,
    // what the page reads the ground's height and an image's reach by; and its nodes and their
    // normals (groundNodes), what the ground is drawn from, read by the page's own WebGL here and by
    // three.js the first time it draws the ground.
    const terrainX = (t, c) => t.extent[0] + (t.extent[2] - t.extent[0]) * c / (t.nx - 1), terrainY = (t, r) => t.extent[1] + (t.extent[3] - t.extent[1]) * r / (t.ny - 1);
    const GRID = TER ? terrainGrid(TER) : null;
    function terrainGrid(t) {
        let step = 1;
        if (ownGL && t.nx * t.ny > 65536 && !gl.getExtension('OES_element_index_uint'))
            while (Math.ceil((t.nx - 1) / step + 1) * Math.ceil((t.ny - 1) / step + 1) > 65536)
                step++;
        const nodes = (n) => { const out = []; for (let i = 0; i < n - 1; i += step)
            out.push(i); out.push(n - 1); return out; };
        const cols = nodes(t.nx), rows = nodes(t.ny), nx = cols.length, ny = rows.length;
        // A cell is drawn only where the terrain covers every node in it.
        const fallback = t.display_fallback, supported = new Uint8Array((nx - 1) * (ny - 1));
        for (let j = 0; j < ny - 1; j++)
            for (let i = 0; i < nx - 1; i++) {
                let ok = 1;
                if (fallback)
                    for (let r = rows[j]; ok && r <= rows[j + 1]; r++)
                        for (let c = cols[i]; c <= cols[i + 1]; c++)
                            if (fallback[r * t.nx + c]) {
                                ok = 0;
                                break;
                            }
                supported[j * (nx - 1) + i] = ok;
            }
        return { cols, rows, x: cols.map(c => terrainX(t, c)), y: rows.map(r => terrainY(t, r)), nx, ny, supported, wide: nx * ny > 65536 };
    }
    function groundNodes(g) {
        const t = TER, { cols, rows, nx, ny } = g;
        const X = (c) => terrainX(t, c), Y = (r) => terrainY(t, r), Z = (c, r) => TZ[r * t.nx + c];
        const v = new Float64Array(nx * ny * 3), normal = new Float32Array(nx * ny * 3);
        rows.forEach((r, j) => cols.forEach((c, i) => {
            const k = (j * nx + i) * 3;
            v[k] = X(c);
            v[k + 1] = Y(r);
            v[k + 2] = Z(c, r);
            // Central differences on the terrain's own nodes, so the relief is shaded at its own cell.
            const c0 = Math.max(0, c - 1), c1 = Math.min(t.nx - 1, c + 1), r0 = Math.max(0, r - 1), r1 = Math.min(t.ny - 1, r + 1);
            const ax = -(Z(c1, r) - Z(c0, r)) / (X(c1) - X(c0)), ay = -(Z(c, r1) - Z(c, r0)) / (Y(r1) - Y(r0)), L = Math.hypot(ax, ay, 1);
            normal[k] = ax / L;
            normal[k + 1] = ay / L;
            normal[k + 2] = 1 / L;
        }));
        return { positions: v, normals: normal };
    }
    const GROUND = GRID && ownGL ? (() => { const nodes = groundNodes(GRID); return { ...GRID, vb: positionBuffer(nodes.positions), nb: buf(nodes.normals) }; })() : null;
    // Every ground image is drawn over the whole ground mesh, its own pixels within its extent and
    // the terrain's relief beyond them (the fragment shader's ``ground``), so all images share one
    // set of triangles, which reach the graphics card the first time an image is shown
    // (drapeBuffers). An image whose extent the terrain does not reach is not drawn. Without terrain
    // an image lies flat at the median ground elevation, drawn as over the terrain but with no relief
    // beneath it, so what it leaves clear is left clear (the shader's ``ground`` below zero).
    const drapeShapes = {};
    let groundIndices = null;
    const GROUND_TRIANGLES = GRID ? 6 * GRID.supported.reduce((sum, ok) => sum + ok, 0) : 0;
    function drapeShape(ex) {
        const key = ex.join(',');
        if (drapeShapes[key])
            return drapeShapes[key];
        const flat = ex[2] > ex[0] && ex[3] > ex[1] ? 6 : 0;
        if (!GRID)
            return drapeShapes[key] = { vb: null, nb: null, ib: null, count: flat, type: gl.UNSIGNED_SHORT, cells: null, extent: ex };
        const g = GRID, lastX = g.nx - 1, lastY = g.ny - 1, reached = flat && ex[2] > g.x[0] && ex[0] < g.x[lastX] && ex[3] > g.y[0] && ex[1] < g.y[lastY];
        return drapeShapes[key] = { vb: GROUND?.vb ?? null, nb: GROUND?.nb ?? null, ib: null, count: reached ? GROUND_TRIANGLES : 0, type: g.wide ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT, cells: [0, 0, lastX, lastY], extent: ex };
    }
    function drapeBuffers(shape) {
        if (shape.ib || !shape.count)
            return;
        const ex = shape.extent;
        if (!GROUND || !shape.cells) {
            shape.vb = positionBuffer([ex[0], ex[1], SZ, ex[2], ex[1], SZ, ex[0], ex[3], SZ, ex[2], ex[3], SZ]);
            shape.nb = buf(new Float32Array([0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1]));
            shape.ib = buf(new Uint16Array([0, 1, 3, 0, 3, 2]), gl.ELEMENT_ARRAY_BUFFER);
            return;
        }
        if (!groundIndices) {
            const g = GROUND, ids = g.wide ? new Uint32Array(GROUND_TRIANGLES) : new Uint16Array(GROUND_TRIANGLES);
            let k = 0;
            for (let j = 0; j < g.ny - 1; j++)
                for (let i = 0; i < g.nx - 1; i++) {
                    if (!g.supported[j * (g.nx - 1) + i])
                        continue;
                    const a = j * g.nx + i, b = a + 1, c = a + g.nx, d = c + 1;
                    ids.set([a, b, d, a, d, c], k);
                    k += 6;
                }
            groundIndices = buf(ids, gl.ELEMENT_ARRAY_BUFFER);
        }
        shape.ib = groundIndices;
    }
    // The device's texture limits, read once: the longest side it takes, and how many samples it may
    // average along a texture seen at a slant, at most 16, the most any graphics hardware offers.
    const MAX_TEXTURE = ownWebGL(() => gl.getParameter(gl.MAX_TEXTURE_SIZE));
    const ANISOTROPIC = ownWebGL(() => gl.getExtension('EXT_texture_filter_anisotropic'));
    const ANISOTROPY = ownWebGL(() => ANISOTROPIC ? Math.min(16, gl.getParameter(ANISOTROPIC.MAX_TEXTURE_MAX_ANISOTROPY_EXT)) : 1);
    function powerOfTwo(n) { let p = 1; while (p < n)
        p *= 2; return p; }
    // A ground image fills the corner of a texture whose sides are powers of two, since WebGL 1 makes
    // mipmaps for no other, its last column and row repeated over the rest so that no level blends
    // its edge with anything else; the share it fills is returned for the shader to scale its
    // coordinates by. An image keeps its own pixels unless it is larger than the device takes, when
    // it is shrunk to fit. Colours are stored multiplied by their opacity, so a clear pixel adds no
    // colour to the pixels filtered with it; the shader divides the opacity out again.
    // Close up, a data image is drawn ``nearest``: each screen pixel takes the colour of the image
    // pixel it falls in, so every cell of its source shows whole and none is blended with its
    // neighbours. A picture of the ground (``image_kind`` ``picture``: the hillshade, a natural
    // colour) is context, not data, and is magnified linearly between its pixels. A surface
    // (``image_kind`` ``surface``: the deposit maps, the zonation's surfaces and the magnetic grids,
    // the owner's decisions of 2 December 2026) is magnified linearly between
    // its pixels too, which are its cells' centres, and its edge is drawn where its interpolated
    // opacity reaches one half, the edge of its mapped cells (the shader's ``ground==2``), so its
    // colours never fade over the cells it leaves clear. Far off, a
    // continuous image is filtered between mipmap levels, each the average of the level above, and
    // anisotropically when seen at a slant. A class image keeps every pixel one class: the nearest
    // pixel, on levels each made by majority (classLevels), and no anisotropic filtering, which
    // averages its samples.
    function uploadDrape(texture, image, classes, nearest = true) {
        const w0 = image.naturalWidth, h0 = image.naturalHeight, fit = classes ? 1 : Math.min(1, MAX_TEXTURE / Math.max(w0, h0, 1));
        const w = Math.max(1, Math.floor(w0 * fit)), h = Math.max(1, Math.floor(h0 * fit)), W = powerOfTwo(w), H = powerOfTwo(h);
        gl.bindTexture(gl.TEXTURE_2D, texture);
        gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        let source = image, context = null;
        if (classes || W !== w0 || H !== h0) {
            const canvas = document.createElement('canvas');
            canvas.width = W;
            canvas.height = H;
            context = canvas.getContext('2d');
            context.imageSmoothingEnabled = fit < 1;
            context.imageSmoothingQuality = 'high';
            context.drawImage(image, 0, 0, w, h);
            context.imageSmoothingEnabled = false;
            if (W > w)
                context.drawImage(canvas, w - 1, 0, 1, h, w, 0, W - w, h);
            if (H > h)
                context.drawImage(canvas, 0, h - 1, W, 1, 0, h, W, H - h);
            source = canvas;
        }
        if (classes && context) {
            const data = context.getImageData(0, 0, W, H).data, levels = classLevels(new Uint32Array(data.buffer, data.byteOffset, W * H), W, H);
            // A class image larger than the device takes starts at its first majority level that fits.
            const first = levels.findIndex(level => Math.max(level.w, level.h) <= MAX_TEXTURE);
            gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 0);
            levels.slice(first).forEach((level, k) => gl.texImage2D(gl.TEXTURE_2D, k, gl.RGBA, level.w, level.h, 0, gl.RGBA, gl.UNSIGNED_BYTE, premultiplied(level.px)));
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST_MIPMAP_NEAREST);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
        }
        else {
            gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 1);
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source);
            gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 0);
            gl.generateMipmap(gl.TEXTURE_2D);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, nearest ? gl.NEAREST : gl.LINEAR);
            if (ANISOTROPIC)
                gl.texParameterf(gl.TEXTURE_2D, ANISOTROPIC.TEXTURE_MAX_ANISOTROPY_EXT, ANISOTROPY);
        }
        return [w / W, h / H];
    }
    // The mipmap levels of a class image: each pixel of a level is the commonest of the four it
    // covers in the level above, the upper left one on a tie, so no level holds a colour no class has.
    function classLevels(pixels, width, height) {
        const levels = [{ w: width, h: height, px: pixels }];
        let w = width, h = height;
        while (w > 1 || h > 1) {
            const above = levels[levels.length - 1].px, nw = Math.max(1, w >> 1), nh = Math.max(1, h >> 1), px = new Uint32Array(nw * nh);
            for (let y = 0; y < nh; y++)
                for (let x = 0; x < nw; x++) {
                    const x0 = 2 * x, x1 = Math.min(2 * x + 1, w - 1), y0 = 2 * y * w, y1 = Math.min(2 * y + 1, h - 1) * w;
                    const a = above[y0 + x0], b = above[y0 + x1], c = above[y1 + x0], d = above[y1 + x1];
                    px[y * nw + x] = a === b || a === c || a === d ? a : b === c || b === d ? b : c === d ? c : a;
                }
            levels.push({ w: nw, h: nh, px });
            w = nw;
            h = nh;
        }
        return levels;
    }
    function premultiplied(pixels) {
        const bytes = new Uint8Array(pixels.buffer.slice(pixels.byteOffset, pixels.byteOffset + pixels.byteLength));
        for (let i = 0; i < bytes.length; i += 4) {
            const a = bytes[i + 3];
            if (a < 255)
                for (let k = i; k < i + 3; k++)
                    bytes[k] = Math.round(bytes[k] * a / 255);
        }
        return bytes;
    }
    const surfaces = (S.surfaces || []).map((sd) => { const shape = drapeShape(sd.extent); return { name: sd.name, shape, count: shape.count, tex: null, image: null, status: shape.count ? 'idle' : 'unsupported', pad: [1, 1] }; });
    let surfaceIndex = surfaces.findIndex((_, i) => S.surfaces[i].visible_default !== false);
    let requestedSurfaceIndex = -1;
    // The ground images are listed by kind: a magnetic map under Magnetics, an IP map under IP, every
    // other under Maps and remote sensing (the list ''). Each list's controls take its suffix.
    const DRAPE_LISTS = ['', 'magnetics', 'ip'];
    // The outlines listed with the maps and remote sensing: the mineral-systems run's candidate areas
    // and trend axes, and the contours and areas the zonation and deposit maps draw between their
    // cell centres.
    const MAP_OUTLINES = ['remote_sensing', 'geochemistry', 'targeting'];
    function drapeList(i) { const category = S.surfaces[i].category || ''; return DRAPE_LISTS.includes(category) ? category : ''; }
    const listSuffix = (list) => list ? `-${list}` : '';
    // The image's state is said under the list holding it; the other lists say nothing.
    function surfaceTextureStatus() {
        const list = surfaceIndex >= 0 ? drapeList(surfaceIndex) : null;
        for (const each of DRAPE_LISTS) {
            const panel = document.getElementById('surface-status' + listSuffix(each));
            if (!panel)
                continue;
            const own = each === list ? surfaceStatusText() : '';
            if (panel.textContent !== own)
                panel.textContent = own;
        }
    }
    function surfaceStatusText() { const status = surfaces[surfaceIndex]?.status; return status === 'unsupported' ? say('No supported local terrain overlaps this raster. Inspect its full native extent in QGIS or the native viewer.') : status === 'loading' ? say('Loading draped image…') : status === 'error' ? say('The selected draped image could not be displayed. Select it again to retry.') : ''; }
    function releaseSurfaceTexture(index) { const surface = surfaces[index]; if (!surface)
        return; valueDrapeGL?.release(index); surface.loadToken = null; if (surface.image) {
        surface.image.onload = surface.image.onerror = null;
        surface.image.removeAttribute('src');
        surface.image = null;
    } if (surface.tex && !contextLost)
        gl.deleteTexture(surface.tex); surface.tex = null; surface.status = surface.count ? 'idle' : 'unsupported'; }
    function ensureSurfaceTexture(index) {
        const surface = surfaces[index];
        if (!surface || !surface.count || surface.tex || surface.image || surface.status === 'loading' || surface.status === 'error' || contextLost)
            return;
        const generation = textureGeneration, token = {};
        surface.loadToken = token;
        surface.status = 'loading';
        surfaceTextureStatus();
        const selected = () => !contextLost && !gl.isContextLost() && generation === textureGeneration && surface.loadToken === token && surfaceIndex === index && groundOpacity > 0;
        function loadImage(source) {
            if (!selected())
                return;
            const image = new Image();
            surface.image = image;
            image.onload = () => {
                // A cancelled load may finish after a selection change or context loss. It must
                // never allocate a hidden texture or bind objects from the previous context.
                if (contextLost || gl.isContextLost() || generation !== textureGeneration || surface.image !== image || surfaceIndex !== index || groundOpacity <= 0)
                    return;
                let texture = null;
                try {
                    drapeBuffers(surface.shape);
                    texture = gl.createTexture();
                    if (!texture)
                        throw Error('Texture unavailable');
                    surface.pad = uploadDrape(texture, image, S.surfaces[index].classes === true, closeUp(S.surfaces[index]) === 'nearest');
                    surface.tex = texture;
                    surface.status = 'ready';
                }
                catch {
                    if (texture && !gl.isContextLost())
                        gl.deleteTexture(texture);
                    surface.status = 'error';
                }
                image.onload = image.onerror = null;
                image.removeAttribute('src');
                surface.image = null;
                surfaceTextureStatus();
                draw();
            };
            image.onerror = () => { if (surface.image !== image)
                return; image.onload = image.onerror = null; image.removeAttribute('src'); surface.image = null; surface.status = 'error'; surfaceTextureStatus(); };
            image.src = source;
        }
        // A surface drawn from its values has no image: the page colours its values (valueDrape).
        const record = S.surfaces[index];
        if (valueDrape.drawn(record)) {
            valueDrape.load(record).then(cells => {
                if (!selected())
                    return;
                try {
                    drapeBuffers(surface.shape);
                    const made = valueDrapeGL.upload(index, record, cells);
                    surface.tex = made.tex;
                    surface.pad = made.pad;
                    surface.status = 'ready';
                }
                catch {
                    surface.status = 'error';
                }
                surfaceTextureStatus();
                updateLegend();
                draw();
            }).catch(() => { if (!selected())
                return; surface.loadToken = null; surface.status = 'error'; surfaceTextureStatus(); });
            return;
        }
        const source = record.image;
        if (source && typeof source === 'object')
            SceneAssets.load(source).then(loadImage).catch(() => { if (!selected())
                return; surface.loadToken = null; surface.status = 'error'; surfaceTextureStatus(); });
        else if (source)
            loadImage(source);
        else {
            surface.loadToken = null;
            surface.status = 'error';
            surfaceTextureStatus();
        }
    }
    // At ground opacity 0 the ground is not drawn (draw), so the image's texture is released until
    // the opacity is raised again.
    function syncSurfaceTexture() { const index = groundOpacity > 0 ? surfaceIndex : -1; if (requestedSurfaceIndex !== index) {
        releaseSurfaceTexture(requestedSurfaceIndex);
        requestedSurfaceIndex = index;
    } if (index >= 0)
        ensureSurfaceTexture(index); surfaceTextureStatus(); }
    // With None chosen in a view of ground images the ground is the grey relief alone, over the
    // terrain's whole extent; a view without ground images draws no ground.
    const RELIEF = TER && (S.surfaces || []).length ? drapeShape(TER.extent) : null;
    // The ground as it is drawn and picked: the chosen image once its texture is on the graphics
    // card, or the relief alone where None is chosen; nothing at ground opacity 0.
    function drawnGround() {
        if (groundOpacity <= 0)
            return null;
        const surf = surfaceIndex >= 0 ? surfaces[surfaceIndex] : null;
        if (surf)
            return surf.shape.ib && surf.tex ? { shape: surf.shape, tex: surf.tex, pad: surf.pad, edge: S.surfaces[surfaceIndex].image_kind === 'surface' } : null;
        if (!RELIEF || !RELIEF.count)
            return null;
        drapeBuffers(RELIEF);
        return { shape: RELIEF, tex: null, pad: [0, 0], edge: false };
    }
    // How an image is drawn close up: as its record says (``image_kinds.ImageKind.texture_filter``),
    // else, on a page written before the record held it, a picture linearly and data by nearest pixel.
    function closeUp(record) { return record.interpolation ?? (record.image_kind === 'picture' ? 'linear' : 'nearest'); }
    // Every layer is listed under the sub-area the view assigned it (a shell under the area heading
    // its inversion), or under the licence-wide group ('') where no single area holds it.
    function layerArea(record) { return record?.area || record?.scope_area || ''; }
    // Textured meshes carry their own colours in an image: a section hung below its line, or sample
    // points indexing a colour strip. Each toggles with its group within its area (its toggle), and
    // its image is decoded only while that toggle is on. The legend reads a group across its areas.
    const texturedGroups = {}, texturedToggles = {};
    // A mesh whose layer opens hidden may keep its geometry in a file beside the page until the layer
    // is first shown (ensureTexturedGeometry), as a shell does.
    function installTextured(m, record) {
        const v = surfaceVertices(record), f = meshFaces(record), wide = v.length / 3 > 65535;
        if (wide)
            gl.getExtension('OES_element_index_uint');
        Object.assign(m, { vb: positionBuffer(v), nb: buf(m.marker ? markerOffsets(v) : normals(v, f)), uvb: buf(b64f(record.uv)), ib: buf(wide ? f : new Uint16Array(f), gl.ELEMENT_ARRAY_BUFFER), count: f.length, type: wide ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT, geometry: 'ready' });
    }
    // How many pixels across a layer's smallest sample marker is drawn at the least (MARKER_GLSL).
    const MARKER_PX = 8;
    // Each vertex's offset from the centre of its marker, four vertices a marker in order: outward, as
    // a normal is, and as long as the marker's circumradius, which MARKER_GLSL grows it by.
    function markerOffsets(v) { const n = new Float32Array(v.length); for (let i = 0; i + 12 <= v.length; i += 12)
        for (let k = 0; k < 3; k++) {
            const c = (v[i + k] + v[i + 3 + k] + v[i + 6 + k] + v[i + 9 + k]) / 4;
            for (let j = 0; j < 12; j += 3)
                n[i + j + k] = v[i + j + k] - c;
        } return n; }
    const textured = (S.textured || []).map((td, i) => {
        const group = td.group || td.name, area = layerArea(td);
        const m = { name: td.name, group, area, toggle: area ? `${area} / ${group}` : group, vb: null, nb: null, uvb: null, ib: null, count: 0, type: gl.UNSIGNED_SHORT, tex: null, image: null, status: 'idle', index: i, alpha: td.alpha == null ? 1 : td.alpha, geometry: 'idle', pad: [0, 0], marker: td.marker_radius_m && td.marker_radius_m > 0 ? td.marker_radius_m : 0 };
        // Under three.js, which reads their geometry itself, the page reads none.
        if (!td.geometry && ownGL)
            installTextured(m, td);
        (texturedGroups[m.group] = texturedGroups[m.group] || []).push(i);
        (texturedToggles[m.toggle] = texturedToggles[m.toggle] || []).push(i);
        return m;
    });
    const isTrench = (m) => !!S.textured[m.index].trench;
    // A trench a drill calculation proposes: a channel at its design's dimensions in one colour, lit so
    // its walls and floor read apart, never a dug and logged one (proposed_trenches.trench_channels).
    const isProposedTrench = (m) => !!S.textured[m.index].trench?.proposed;
    function ensureTexturedGeometry(m) {
        const record = S.textured[m.index];
        if (m.geometry !== 'idle' || !record.geometry || contextLost)
            return;
        const generation = textureGeneration;
        m.geometry = 'loading';
        SceneAssets.load(record.geometry).then(geometry => { if (contextLost || generation !== textureGeneration)
            return; installTextured(m, { ...record, ...geometry }); layerLoadStatus(); draw(); })
            .catch(() => { if (generation !== textureGeneration)
            return; m.geometry = 'error'; layerLoadStatus(); });
    }
    // Whether the sections are drawn each on its own stretch (their ``stretch_image``) rather than
    // on the fixed scale of their quantity's shells, the reader's choice in the legend.
    let sectionStretch = false;
    function setSectionStretch(on) {
        if (on === sectionStretch)
            return;
        const focused = document.activeElement?.id === 'section-stretch';
        sectionStretch = on;
        textured.forEach(m => { if (S.textured[m.index].stretch_image && (m.tex || m.image || m.status !== 'idle'))
            releaseTexturedTexture(m); });
        updateLegend();
        draw();
        if (focused)
            document.getElementById('section-stretch')?.focus();
    }
    const texturedVisible = {};
    Object.keys(texturedToggles).forEach(t => { texturedVisible[t] = texturedToggles[t].some(i => S.textured[i].visible_default !== false); });
    function releaseTexturedTexture(m) { m.loadToken = null; if (m.image) {
        m.image.onload = m.image.onerror = null;
        m.image.removeAttribute('src');
        m.image = null;
    } if (m.tex && !contextLost)
        gl.deleteTexture(m.tex); m.tex = null; m.status = 'idle'; }
    function ensureTexturedTexture(m) {
        if (m.tex || m.image || m.status === 'loading' || m.status === 'error' || contextLost)
            return;
        const record = S.textured[m.index], generation = textureGeneration, token = {};
        m.status = 'loading';
        m.loadToken = token;
        function loadImage(source) {
            if (m.loadToken !== token || contextLost || generation !== textureGeneration)
                return;
            if (!texturedVisible[m.toggle]) {
                m.loadToken = null;
                m.status = 'idle';
                return;
            }
            const image = new Image();
            m.image = image;
            image.onload = () => {
                if (contextLost || gl.isContextLost() || generation !== textureGeneration || m.image !== image)
                    return;
                let texture = null;
                // A section's or a trench's picture is filtered far off as a ground image is (uploadDrape):
                // close up each screen pixel takes the picture's pixel it falls in, and far off the mipmap
                // levels, averaged for a continuous picture and by majority for a class picture, so a
                // licence-wide view no longer picks one cell in many for each screen pixel, which drew the
                // sections as flickering stripes. A colour strip the sample markers index (one pixel high)
                // is drawn from its pixels alone, since each marker takes one swatch of it.
                try {
                    texture = gl.createTexture();
                    if (!texture)
                        throw Error('Texture unavailable');
                    if (image.naturalHeight > 1) {
                        m.pad = uploadDrape(texture, image, !!record.legend?.classes, record.interpolation === 'nearest');
                    }
                    else {
                        gl.bindTexture(gl.TEXTURE_2D, texture);
                        gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);
                        gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 1);
                        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, image);
                        gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 0);
                        const filter = record.interpolation === 'nearest' ? gl.NEAREST : gl.LINEAR;
                        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter);
                        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filter);
                        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
                        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
                        m.pad = [0, 0];
                    }
                    m.tex = texture;
                    m.status = 'ready';
                }
                catch {
                    if (texture && !gl.isContextLost())
                        gl.deleteTexture(texture);
                    m.status = 'error';
                }
                image.onload = image.onerror = null;
                image.removeAttribute('src');
                m.image = null;
                draw();
            };
            image.onerror = () => { if (m.image !== image)
                return; image.onload = image.onerror = null; m.image = null; m.status = 'error'; };
            image.src = source;
        }
        const source = sectionStretch && record.stretch_image ? record.stretch_image : record.image;
        if (source && typeof source === 'object')
            SceneAssets.load(source).then(loadImage).catch(() => { if (m.loadToken !== token)
                return; m.loadToken = null; m.status = 'error'; });
        else
            loadImage(source);
    }
    function syncTexturedTextures() {
        textured.forEach(m => {
            if (texturedVisible[m.toggle]) {
                ensureTexturedGeometry(m);
                ensureTexturedTexture(m);
            }
            else {
                if (m.geometry === 'error')
                    m.geometry = 'idle';
                if (m.tex || m.image || m.status === 'loading')
                    releaseTexturedTexture(m);
            }
        });
    }
    function syncBodies() { meshes.forEach((_, i) => ensureBody(i)); syncPieces(); layerLoadStatus(); }
    // A shell's solid is often many separate pieces, and on a licence-wide view its smallest, a cell
    // or two of the model each, read as flecks scattered over the ground. Display's "Hide pieces
    // smaller than 8 model cells", on when the page opens (the owner's decision of 3 December 2026),
    // leaves out every piece whose volume is less than MIN_PIECE_CELLS of the model's display cells;
    // the shell's records, details and volumes stay whole. A piece is a set of triangles joined
    // through their corners, its volume that of the closed surface it bounds. A shell whose geometry
    // arrives after opening is filtered as it is installed, so it never shows its flecks first.
    const MIN_PIECE_CELLS = 8;
    let hideSmallPieces = true;
    // A closed piece is measured by the volume it bounds. An open one (a shell cut by the ground or
    // the model's edge) bounds none, and the same sum over it is meaningless, near nought for a broad
    // sheet; it is measured instead by its bounding box, each side at least one display cell, so a
    // broad open piece stays and only a small one goes.
    function largePieceFaces(v, f, least, cell) {
        const n = v.length / 3, parent = new Int32Array(n);
        for (let i = 0; i < n; i++)
            parent[i] = i;
        const root = (i) => { while (parent[i] !== i) {
            parent[i] = parent[parent[i]];
            i = parent[i];
        } return i; };
        for (let k = 0; k < f.length; k += 3) {
            const a = root(f[k]), b = root(f[k + 1]), c = root(f[k + 2]);
            parent[b] = a;
            parent[root(c)] = a;
        }
        // The volume each piece bounds, from the tetrahedra its triangles make with one fixed point.
        const volume = new Map(), x0 = v[0], y0 = v[1], z0 = v[2];
        for (let k = 0; k < f.length; k += 3) {
            const a = f[k] * 3, b = f[k + 1] * 3, c = f[k + 2] * 3;
            const ax = v[a] - x0, ay = v[a + 1] - y0, az = v[a + 2] - z0, bx = v[b] - x0, by = v[b + 1] - y0, bz = v[b + 2] - z0, cx = v[c] - x0, cy = v[c + 1] - y0, cz = v[c + 2] - z0;
            const piece = root(f[k]);
            volume.set(piece, (volume.get(piece) ?? 0) + (ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx)) / 6);
        }
        // A piece is closed when each of its edges joins exactly two of its triangles.
        const uses = new Map(), edge = (a, b) => a < b ? a * n + b : b * n + a;
        for (let k = 0; k < f.length; k += 3)
            for (let e = 0; e < 3; e++) {
                const key = edge(f[k + e], f[k + (e + 1) % 3]);
                uses.set(key, (uses.get(key) ?? 0) + 1);
            }
        const open = new Set(), box = new Map();
        for (let k = 0; k < f.length; k += 3) {
            const piece = root(f[k]);
            for (let e = 0; e < 3; e++) {
                if (uses.get(edge(f[k + e], f[k + (e + 1) % 3])) !== 2)
                    open.add(piece);
                const i = f[k + e] * 3, b = box.get(piece);
                if (!b)
                    box.set(piece, [v[i], v[i + 1], v[i + 2], v[i], v[i + 1], v[i + 2]]);
                else
                    for (let d = 0; d < 3; d++) {
                        b[d] = Math.min(b[d], v[i + d]);
                        b[d + 3] = Math.max(b[d + 3], v[i + d]);
                    }
            }
        }
        const size = (piece) => {
            if (!open.has(piece))
                return Math.abs(volume.get(piece));
            const b = box.get(piece);
            return Math.max(b[3] - b[0], cell) * Math.max(b[4] - b[1], cell) * Math.max(b[5] - b[2], cell);
        };
        const keep = new Map();
        const kept = [];
        for (let k = 0; k < f.length; k += 3) {
            const piece = root(f[k]);
            let ok = keep.get(piece);
            if (ok === undefined) {
                ok = size(piece) >= least;
                keep.set(piece, ok);
            }
            if (ok)
                kept.push(f[k], f[k + 1], f[k + 2]);
        }
        return new Uint32Array(kept);
    }
    // The geometry a shell draws and is picked by: its solid (or whole shell), less its small pieces
    // while the switch is on; and alike the geometry of its part beyond the depth of investigation.
    function drawnBody(m) { const own = m.judged ? m.solid : m.full; return hideSmallPieces && m.large ? m.large : own; }
    function drawnBeyond(m) { return hideSmallPieces && m.beyondLarge ? m.beyondLarge : m.beyondFull ?? null; }
    // A surface's pieces of at least MIN_PIECE_CELLS of its model's cells, drawn from its own buffers.
    function largePieces(source, own, cell) {
        const faces = largePieceFaces(surfaceVertices(source), meshFaces(source), MIN_PIECE_CELLS * cell ** 3, cell);
        return { faces, mesh: { vb: own.vb, nb: own.nb, ib: buf(own.type === gl.UNSIGNED_INT ? faces : new Uint16Array(faces), gl.ELEMENT_ARRAY_BUFFER), count: faces.length, type: own.type, cullBox: own.cullBox ?? null } };
    }
    // three.js draws a shell from its own buffers (the page's are never made); when the switch moves
    // it reads again each shell the switch acts on (reshape).
    let threePieces = hideSmallPieces;
    function syncPieces() {
        if (!ownGL) {
            if (three && threePieces !== hideSmallPieces)
                S.bodies.forEach((bd, i) => { if (bd.display_cell_m)
                    three.reshape(`body:${i}`); });
            threePieces = hideSmallPieces;
            return;
        }
        meshes.forEach((m, i) => {
            if (m.geometry !== 'ready')
                return;
            if (hideSmallPieces && m.large === undefined && visible[i]) {
                const source = m.outlineSource;
                m.large = null;
                if (source && m.cell) {
                    const large = largePieces(source, m.judged ? m.solid : m.full, m.cell);
                    m.largeFaces = large.faces;
                    m.large = large.mesh;
                }
            }
            if (hideSmallPieces && showBeyond && m.beyondLarge === undefined && m.beyondFull && visible[i])
                m.beyondLarge = m.beyondSource && m.cell ? largePieces(m.beyondSource, m.beyondFull, m.cell).mesh : null;
            const drawn = drawnBody(m);
            if (m.ib !== drawn.ib)
                Object.assign(m, { vb: drawn.vb, nb: drawn.nb, ib: drawn.ib, count: drawn.count, type: drawn.type });
            const beyond = drawnBeyond(m);
            if (beyond && m.beyond.ib !== beyond.ib)
                Object.assign(m.beyond, { vb: beyond.vb, nb: beyond.nb, ib: beyond.ib, count: beyond.count, type: beyond.type, cullBox: beyond.cullBox ?? null });
        });
    }
    // Whether a shell's part beyond its depth of investigation is drawn: while the switch is on, its
    // shell is drawn and its geometry is installed.
    function beyondShown(i) { return showBeyond && !!visible[i] && meshes[i].beyond.count > 0; }
    // Ground elevation for anything drawn on the surface; without terrain or a drape, the model top.
    const GZ = (TER || surfaces.length) ? terrainZ : function () { return B.zmax; };
    // A trace on the ground is densified to about one terrain cell, so it follows the relief
    // instead of cutting through the hill between its vertices.
    function densify(pts) {
        const out = [];
        for (let i = 0; i < pts.length; i++) {
            const p = pts[i];
            if (i > 0 && TSTEP > 0) {
                const q = pts[i - 1], d = Math.hypot(p[0] - q[0], p[1] - q[1]), n = Math.min(300, Math.floor(d / TSTEP));
                for (let k = 1; k <= n; k++) {
                    const t = k / (n + 1);
                    out.push([q[0] + (p[0] - q[0]) * t, q[1] + (p[1] - q[1]) * t]);
                }
            }
            out.push([p[0], p[1]]);
        }
        return out;
    }
    function onGround(pts, lift) {
        const d = densify(pts), arr = [];
        d.forEach(p => arr.push(p[0], p[1], GZ(p[0], p[1]) + lift));
        return { vb: positionBuffer(arr), count: d.length };
    }
    const LIFT = Math.max(4, span / 700);
    const lines = [];
    if (ownGL)
        (S.boundary || []).forEach(ring => { lines.push(onGround(ring, LIFT * 0.5)); });
    // Delivered interpretation outlines (a digitised anomaly map, mapped bodies) sit just above the ground image.
    // Outlines are ribbons, not lines: WebGL caps line width at one pixel on most platforms, and a
    // one-pixel trace over a coloured drape - or under a body drawn at its true elevation - is
    // hard to see. Narrow ribbons preserve the colour without obscuring nearby measurements.
    const RIBBON_M = Math.max(1.5, span / 1200);
    // A layer may ask for narrower ribbons (``line_width``, a share of RIBBON_M): the contours drawn
    // between a grid's cell centres, many lines close together over their own ground image.
    function ribbon(pts, lift, share = 1) {
        const d = densify(pts), v = [], half = RIBBON_M / 2 * share;
        for (let i = 1; i < d.length; i++) {
            const a = d[i - 1], b = d[i];
            const ux = b[0] - a[0], uy = b[1] - a[1], L = Math.hypot(ux, uy);
            if (L < 1e-6)
                continue;
            const nx = -uy / L * half, ny = ux / L * half, az = GZ(a[0], a[1]) + lift, bz = GZ(b[0], b[1]) + lift;
            v.push(a[0] - nx, a[1] - ny, az, a[0] + nx, a[1] + ny, az, b[0] + nx, b[1] + ny, bz, a[0] - nx, a[1] - ny, az, b[0] + nx, b[1] + ny, bz, b[0] - nx, b[1] - ny, bz);
        }
        return v.length ? { vb: positionBuffer(v), count: v.length / 3, tri: true } : null;
    }
    // A dotted outline (the areas' since 24 November 2026, the owner's choice) is the ribbon drawn
    // in dots that keep their size on the screen (DOTTED_GLSL): its uv.y is the distance along the
    // line. Far off a ribbon a few metres wide is under a pixel across, too thin to carry dots, so
    // the vertex shader widens it as it widens a hole's trace (SceneDrillLogs drill mode 1: each edge
    // moves out along its normal, the ribbon's across direction, until the ribbon is DOT_PX pixels
    // across), and picking widens it alike. DOT_PX is also each dot's length, so a dot is square, and
    // DOT_SPACING_PX the least spacing of the dots' centres.
    const DOT_PX = 3, DOT_SPACING_PX = 6;
    function dottedRibbon(pts, lift) {
        const d = densify(pts), v = [], n = [], uv = [], half = RIBBON_M / 2;
        let along = 0;
        for (let i = 1; i < d.length; i++) {
            const a = d[i - 1], b = d[i];
            const ux = b[0] - a[0], uy = b[1] - a[1], L = Math.hypot(ux, uy);
            if (L < 1e-6)
                continue;
            const cx = -uy / L, cy = ux / L, nx = cx * half, ny = cy * half, az = GZ(a[0], a[1]) + lift, bz = GZ(b[0], b[1]) + lift, s0 = along, s1 = along + L;
            along = s1;
            v.push(a[0] - nx, a[1] - ny, az, a[0] + nx, a[1] + ny, az, b[0] + nx, b[1] + ny, bz, a[0] - nx, a[1] - ny, az, b[0] + nx, b[1] + ny, bz, b[0] - nx, b[1] - ny, bz);
            for (const side of [-1, 1, 1, -1, 1, -1])
                n.push(cx * side, cy * side, 0);
            uv.push(1, s0, 1, s0, 1, s1, 1, s0, 1, s1, 1, s1);
        }
        return v.length ? { vb: positionBuffer(v), nb: buf(new Float32Array(n)), uvb: buf(new Float32Array(uv)), count: v.length / 3, tri: true, drill: 1, radius: half, minimum_px: DOT_PX } : null;
    }
    // The height of the ground the page draws at (x, y): the ground mesh's flat triangles, each cell
    // split along its diagonal from its south-west node to its north-east one (drapeBuffers), not the
    // grid read between its four nodes as terrainZ reads it. On a slope the two differ by more than a
    // rim's lift, so a rim on terrainZ would sink under the ground it outlines.
    // The cell of the sorted node coordinates ``nodes`` that holds ``v``: the last node at or before it.
    function gridCell(nodes, v) { let lo = 0, hi = nodes.length - 2; while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (nodes[mid] <= v)
            lo = mid;
        else
            hi = mid - 1;
    } return Math.max(0, Math.min(nodes.length - 2, lo)); }
    function drawnZ(x, y) {
        if (!GRID)
            return GZ(x, y);
        const gx = GRID.x, gy = GRID.y;
        const i = gridCell(gx, x), j = gridCell(gy, y), tx = Math.max(0, Math.min(1, (x - gx[i]) / (gx[i + 1] - gx[i]))), ty = Math.max(0, Math.min(1, (y - gy[j]) / (gy[j + 1] - gy[j])));
        const sw = terrainZ(gx[i], gy[j]), se = terrainZ(gx[i + 1], gy[j]), nw = terrainZ(gx[i], gy[j + 1]), ne = terrainZ(gx[i + 1], gy[j + 1]);
        return tx >= ty ? sw + tx * (se - sw) + ty * (ne - se) : sw + ty * (nw - sw) + tx * (ne - nw);
    }
    // The points of ``pts`` with every crossing of an edge of the drawn ground's triangles between
    // them, so a line through them on drawnZ follows the ground's every bend: between two crossings
    // the ground is one flat triangle. Within each grid cell the diagonal is crossed where the share
    // of the cell's width and of its height reached are equal.
    function groundSplit(pts) {
        if (!GRID || pts.length < 2)
            return pts.slice();
        const gx = GRID.x, gy = GRID.y, out = [pts[0]];
        const lines = (grid, v0, v1) => { const lo = Math.min(v0, v1), hi = Math.max(v0, v1), out = []; for (let i = gridCell(grid, lo); i < grid.length && grid[i] < hi; i++)
            if (grid[i] > lo)
                out.push(grid[i]); return out; };
        const cell = gridCell;
        for (let k = 1; k < pts.length; k++) {
            const a = pts[k - 1], b = pts[k], dx = b[0] - a[0], dy = b[1] - a[1], at = (t) => [a[0] + dx * t, a[1] + dy * t];
            const ts = [0, 1, ...lines(gx, a[0], b[0]).map(x => (x - a[0]) / dx), ...lines(gy, a[1], b[1]).map(y => (y - a[1]) / dy)].sort((p, q) => p - q);
            const all = [...ts];
            for (let s = 1; s < ts.length; s++) {
                const t0 = ts[s - 1], t1 = ts[s];
                if (t1 - t0 < 1e-9)
                    continue;
                const m = at((t0 + t1) / 2), i = cell(gx, m[0]), j = cell(gy, m[1]);
                const f = (t) => { const p = at(t); return (p[0] - gx[i]) / (gx[i + 1] - gx[i]) - (p[1] - gy[j]) / (gy[j + 1] - gy[j]); }, f0 = f(t0), f1 = f(t1);
                if (f0 * f1 < 0)
                    all.push(t0 + (t1 - t0) * f0 / (f0 - f1));
            }
            all.sort((p, q) => p - q).forEach(t => { if (t > 0)
                out.push(at(t)); });
        }
        return out;
    }
    // A ring on the drawn ground half ``half`` metres wide, each segment's vertices carrying its
    // across direction and their side and end of it, which drill mode 3 widens, lengthens and lifts.
    function rimRibbon(pts, half) {
        const d = groundSplit(pts), v = [], n = [], uv = [];
        for (let i = 1; i < d.length; i++) {
            const a = d[i - 1], b = d[i], ux = b[0] - a[0], uy = b[1] - a[1], L = Math.hypot(ux, uy);
            if (L < 1e-6)
                continue;
            const cx = -uy / L, cy = ux / L, az = drawnZ(a[0], a[1]), bz = drawnZ(b[0], b[1]);
            for (const [p, z, side, end] of [[a, az, -1, -1], [a, az, 1, -1], [b, bz, 1, 1], [a, az, -1, -1], [b, bz, 1, 1], [b, bz, -1, 1]]) {
                v.push(p[0] + cx * half * side, p[1] + cy * half * side, z);
                n.push(cx, cy, 0);
                uv.push(side, end);
            }
        }
        return v.length ? { positions: v, normals: n, uvs: uv, radius: half, minimum_px: RIM_PX } : null;
    }
    // A trench shown is left out of the ground (TRENCH_CUT_GLSL) and outlined around its opening by a
    // rim that keeps RIM_PX pixels' width far off, lifted RIM_LIFT_PX pixels' worth of metres, so a
    // trench a few metres across shows at licence scale while its channel shows open close up. Both
    // follow the trenches shown, rebuilt when that changes (trenchCut).
    const RIM_PX = 3, RIM_LIFT_PX = 2, RIM_HALF_M = 0.05;
    // A proposed trench's stretch dug neither as trench nor by a pit is a dashed line on the ground,
    // DASH_M metres on and DASH_GAP_M off, UNDUG_HALF_M either side of its line.
    const DASH_M = 2, DASH_GAP_M = 2, UNDUG_HALF_M = 0.1;
    function groundDashes(line) {
        const out = [];
        if (line.length < 2)
            return out;
        const [a, b] = [line[0], line[line.length - 1]], L = Math.hypot(b[0] - a[0], b[1] - a[1]);
        for (let s = 0; s < L; s += DASH_M + DASH_GAP_M) {
            const e = Math.min(L, s + DASH_M), at = (d) => [a[0] + (b[0] - a[0]) * d / L, a[1] + (b[1] - a[1]) * d / L];
            out.push([at(s), at(e)]);
        }
        return out;
    }
    const cutTextures = ownWebGL(() => ({ cells: gl.createTexture(), list: gl.createTexture(), segs: gl.createTexture() }));
    let cutKey = null, cutGrid = [0, 0, 1, 0], cutSize = [1, 1, 1, 1], cutRows = 1, rims = [];
    function byteTexture(texture, { width, height, data }) {
        gl.bindTexture(gl.TEXTURE_2D, texture);
        gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);
        gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 0);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, data);
        for (const name of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER])
            gl.texParameteri(gl.TEXTURE_2D, name, gl.NEAREST);
        for (const name of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T])
            gl.texParameteri(gl.TEXTURE_2D, name, gl.CLAMP_TO_EDGE);
    }
    // Each texture holds a texel before any trench is shown, so a ground draw never samples an empty one.
    if (ownGL) {
        for (const texture of Object.values(cutTextures))
            byteTexture(texture, { width: 1, height: 1, data: new Uint8Array(4) });
        gl.bindTexture(gl.TEXTURE_2D, null);
    }
    // A whole number in a texel's red, green and blue, as cutNumber reads it.
    function put24(data, at, value) { const v = Math.max(0, Math.min(16777215, Math.round(value))); data[at] = (v >> 16) & 255; data[at + 1] = (v >> 8) & 255; data[at + 2] = v & 255; }
    // The ring around a footprint's opening: its left edge out, its right edge back, closed.
    function footprintRing(line, half) {
        const left = [], right = [];
        for (let i = 0; i < line.length; i++) {
            const a = line[Math.max(0, i - 1)], b = line[Math.min(line.length - 1, i + 1)];
            let ux = b[0] - a[0], uy = b[1] - a[1];
            const L = Math.hypot(ux, uy) || 1;
            ux /= L;
            uy /= L;
            left.push([line[i][0] - uy * half, line[i][1] + ux * half]);
            right.push([line[i][0] + uy * half, line[i][1] - ux * half]);
        }
        return [...left, ...right.reverse(), left[0]];
    }
    // The cut and the rims of the trenches ``shown`` (their indices among the textured layers), the
    // legs laid in textures of at most ``most`` texels a side; both engines draw from it.
    function trenchCutOf(shown, most) {
        const legs = [], rims = [];
        for (const index of shown) {
            const trench = S.textured[index].trench, colour = trench.outline_rgb || trench.footprint?.outline_rgb || drillStyle.trench_color;
            for (const f of trench.openings ?? (trench.footprint ? [trench.footprint] : [])) {
                if (!(f.half_width_m > 0) || f.line.length < 2)
                    continue;
                for (let i = 1; i < f.line.length; i++)
                    legs.push([f.line[i - 1][0] - O[0], f.line[i - 1][1] - O[1], f.line[i][0] - O[0], f.line[i][1] - O[1], f.half_width_m]);
                const ring = rimRibbon(footprintRing(f.line, f.half_width_m), RIM_HALF_M);
                if (ring)
                    rims.push({ ...ring, lift_px: RIM_LIFT_PX, colour });
            }
            // The stretches of a proposed trench's line dug neither way, dashed on the ground.
            for (const line of trench.undug || [])
                for (const dash of groundDashes(line)) {
                    const ribbon = rimRibbon(dash, UNDUG_HALF_M);
                    if (ribbon)
                        rims.push({ ...ribbon, lift_px: RIM_LIFT_PX, colour });
                }
        }
        legs.splice(most);
        if (!legs.length)
            return { textures: null, grid: [0, 0, 1, 0], size: [1, 1, 1, 1], rows: 1, rims };
        let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
        for (const [ax, ay, bx, by, h] of legs) {
            x0 = Math.min(x0, ax - h, bx - h);
            y0 = Math.min(y0, ay - h, by - h);
            x1 = Math.max(x1, ax + h, bx + h);
            y1 = Math.max(y1, ay + h, by + h);
        }
        // Cells of at least 4 m, at most 256 along either side of the legs' box.
        const cell = Math.max(4, Math.max(x1 - x0, y1 - y0) / 256), nx = Math.floor((x1 - x0) / cell) + 1, ny = Math.floor((y1 - y0) / cell) + 1;
        const lists = Array.from({ length: nx * ny }, () => []);
        legs.forEach(([ax, ay, bx, by, h], k) => {
            const i0 = Math.floor((Math.min(ax, bx) - h - x0) / cell), i1 = Math.floor((Math.max(ax, bx) + h - x0) / cell);
            const j0 = Math.floor((Math.min(ay, by) - h - y0) / cell), j1 = Math.floor((Math.max(ay, by) + h - y0) / cell);
            for (let j = Math.max(0, j0); j <= Math.min(ny - 1, j1); j++)
                for (let i = Math.max(0, i0); i <= Math.min(nx - 1, i1); i++)
                    if (lists[j * nx + i].length < CUT_LEGS)
                        lists[j * nx + i].push(k);
        });
        const total = lists.reduce((sum, list) => sum + list.length, 0), width = 256, height = Math.max(1, Math.ceil(total / width));
        const cells = new Uint8Array(nx * ny * 4), list = new Uint8Array(width * height * 4), segs = new Uint8Array(5 * legs.length * 4);
        let next = 0;
        lists.forEach((own, c) => { put24(cells, 4 * c, next); cells[4 * c + 3] = own.length; for (const k of own) {
            put24(list, 4 * next, k);
            next++;
        } });
        legs.forEach(([ax, ay, bx, by, h], k) => [ax - x0, ay - y0, bx - x0, by - y0, h].forEach((value, j) => put24(segs, 4 * (5 * k + j), value * 100)));
        return { textures: { cells: { width: nx, height: ny, data: cells }, list: { width, height, data: list }, segs: { width: 5, height: legs.length, data: segs } }, grid: [x0, y0, cell, 1], size: [nx, ny, width, height], rows: legs.length, rims };
    }
    function trenchCut() {
        if (contextLost)
            return;
        const shown = textured.filter(m => isTrench(m) && texturedVisible[m.toggle] && m.count > 0), key = shown.map(m => m.index).join(',');
        if (key === cutKey)
            return;
        cutKey = key;
        for (const rim of rims)
            for (const buffer of [rim.vb, rim.nb, rim.uvb])
                if (buffer)
                    gl.deleteBuffer(buffer);
        const cut = trenchCutOf(shown.map(m => m.index), MAX_TEXTURE);
        rims = cut.rims.map(r => ({ vb: positionBuffer(r.positions), nb: buf(new Float32Array(r.normals)), uvb: buf(new Float32Array(r.uvs)), count: r.positions.length / 3, tri: true, drill: 3, radius: r.radius, minimum_px: r.minimum_px, lift_px: r.lift_px, col: r.colour }));
        cutGrid = cut.grid;
        cutSize = cut.size;
        cutRows = cut.rows;
        if (!cut.textures)
            return;
        byteTexture(cutTextures.cells, cut.textures.cells);
        byteTexture(cutTextures.list, cut.textures.list);
        byteTexture(cutTextures.segs, cut.textures.segs);
        gl.bindTexture(gl.TEXTURE_2D, null);
    }
    // The cut's textures on units 1-3 and its numbers, for a ground draw; unit 0 stays the active one.
    function applyCut() {
        gl.uniform4f(CUT.grid, cutGrid[0], cutGrid[1], cutGrid[2], cutGrid[3]);
        gl.uniform4f(CUT.size, cutSize[0], cutSize[1], cutSize[2], cutSize[3]);
        gl.uniform1f(CUT.rows, cutRows);
        [cutTextures.cells, cutTextures.list, cutTextures.segs].forEach((texture, i) => { gl.activeTexture(gl.TEXTURE1 + i); gl.bindTexture(gl.TEXTURE_2D, texture); });
        gl.uniform1i(CUT.cells, 1);
        gl.uniform1i(CUT.list, 2);
        gl.uniform1i(CUT.segs, 3);
        gl.activeTexture(gl.TEXTURE0);
    }
    // One set per source - the IP lines, the walked ground, a delivered interpretation - each with
    // its own toggle, because they answer different questions and a reader wants one of them at a
    // time.
    const overlayBufs = [], overlayVisible = [], overlayRings = [], overlayLoads = [], overlayStatus = [];
    function overlayLoadStatus(oi) { const label = document.getElementById('overlay-status-' + oi); if (!label)
        return; label.textContent = overlayStatus[oi] === 'loading' ? say('Loading selected context…') : overlayStatus[oi] === 'error' ? say('The selected context could not be loaded or verified. Toggle it off and on to retry.') : ''; }
    function releaseOverlay(oi) { overlayLoads[oi] = null; for (let i = overlayBufs.length - 1; i >= 0; i--) {
        const mesh = overlayBufs[i];
        if (mesh.ov !== oi)
            continue;
        if (!contextLost)
            for (const buffer of [mesh.vb, mesh.nb, mesh.uvb])
                if (buffer)
                    gl.deleteBuffer(buffer);
        overlayBufs.splice(i, 1);
    } overlayRings[oi] = null; overlayStatus[oi] = 'idle'; overlayLoadStatus(oi); if (inspector)
        inspector.setOverlays(overlayBufs); }
    function ensureOverlay(oi) {
        if (!overlayVisible[oi] || overlayRings[oi] || overlayLoads[oi] || overlayStatus[oi] === 'error' || contextLost)
            return;
        const ov = S.overlays[oi], token = {}, generation = textureGeneration;
        overlayLoads[oi] = token;
        overlayStatus[oi] = 'loading';
        overlayLoadStatus(oi);
        const selected = () => overlayVisible[oi] && !contextLost && generation === textureGeneration && overlayLoads[oi] === token;
        function installRings(rings) {
            if (!selected())
                return;
            const cols = {};
            ov.classes.forEach(c => { cols[c.key] = c.colour; });
            // Under three.js, which lays its own ribbons, each ring is listed for its details alone.
            overlayRings[oi] = rings;
            rings.forEach((r, ri) => { const o = (!ownGL ? { vb: null, count: 0 } : ov.line_style === 'dotted' ? dottedRibbon(r.pts, LIFT * (r.lift || 1)) : ribbon(r.pts, LIFT * (r.lift || 1), ov.line_width ?? 1)); if (o) {
                o.col = cols[r.cls] || [0.9, 0.5, 0.1];
                o.ov = oi;
                o.ri = ri;
                o.feature = r;
                overlayBufs.push(o);
            } });
            overlayLoads[oi] = null;
            overlayStatus[oi] = 'ready';
            overlayLoadStatus(oi);
            if (inspector) {
                inspector.setOverlays(overlayBufs);
                draw();
            }
        }
        if (Array.isArray(ov.rings))
            installRings(ov.rings);
        else
            SceneAssets.load(ov.rings).then(installRings).catch(() => { if (!selected())
                return; releaseOverlay(oi); overlayStatus[oi] = 'error'; overlayLoadStatus(oi); });
    }
    (S.overlays || []).forEach((ov, oi) => { overlayVisible[oi] = ov.visible_default !== false; ensureOverlay(oi); });
    // Ground reference: a grid at the median ground elevation, so depth below surface is readable.
    const GEXT = (surfaces.length ? surfaces[0] : null) ? S.surfaces[0].extent : [B.emin, B.nmin, B.emax, B.nmax];
    function niceStep(span) { const raw = span / 6; const p = Math.pow(10, Math.floor(Math.log10(raw))); const n = raw / p; return (n >= 5 ? 5 : n >= 2 ? 2 : 1) * p; }
    const STEP = niceStep(Math.max(GEXT[2] - GEXT[0], GEXT[3] - GEXT[1]));
    const gridE = [], gridN = [];
    for (let x = Math.ceil(GEXT[0] / STEP) * STEP; x <= GEXT[2]; x += STEP)
        gridE.push(x);
    for (let y = Math.ceil(GEXT[1] / STEP) * STEP; y <= GEXT[3]; y += STEP)
        gridN.push(y);
    // The grid follows the ground, one segment per terrain cell, so it reads as a surface.
    function gridOn(drop) {
        const arr = [];
        function seg(x0, y0, x1, y1) {
            const d = Math.hypot(x1 - x0, y1 - y0);
            const n = Math.max(1, TSTEP > 0 ? Math.min(400, Math.ceil(d / TSTEP)) : 1);
            let px = x0, py = y0, pz = GZ(x0, y0) - drop;
            for (let k = 1; k <= n; k++) {
                const t = k / n, x = x0 + (x1 - x0) * t, y = y0 + (y1 - y0) * t, z = GZ(x, y) - drop;
                arr.push(px, py, pz, x, y, z);
                px = x;
                py = y;
                pz = z;
            }
        }
        gridE.forEach(x => seg(x, GEXT[1], x, GEXT[3]));
        gridN.forEach(y => seg(GEXT[0], y, GEXT[2], y));
        seg(GEXT[0], GEXT[1], GEXT[2], GEXT[1]);
        seg(GEXT[2], GEXT[1], GEXT[2], GEXT[3]);
        seg(GEXT[2], GEXT[3], GEXT[0], GEXT[3]);
        seg(GEXT[0], GEXT[3], GEXT[0], GEXT[1]);
        return lineSet(arr);
    }
    // The grid lines are lifted a little off the ground, which is drawn opaque where nothing lies
    // beneath it: the ground's triangles and the lines' interpolated heights part by a fraction of
    // a terrain cell's relief, and lines laid exactly on it would break up behind it.
    const groundGrid = gridOn(-Math.max(1, LIFT * 0.25));
    const RL_TOP = TER ? Math.max(TER.max, B.zmax) : B.zmax, RL_STEP = niceStep(Math.max(1, RL_TOP - B.zmin)), rlTicks = [];
    // The floor is level at one elevation under everything drawn: the bottom of a true-scale box
    // whose top is the ground grid, to read positions and depths against wherever the camera
    // stands. The RL post runs from it to the top of the ground.
    const FLOOR_RL = Math.floor(B.zmin / RL_STEP) * RL_STEP;
    for (let z = FLOOR_RL; z <= RL_TOP; z += RL_STEP)
        rlTicks.push(z);
    const rlPost = (() => { if (localHole || rlTicks.length < 2)
        return null; const x = GEXT[0], y = GEXT[1], d = STEP * 0.12, arr = [x, y, rlTicks[0], x, y, rlTicks[rlTicks.length - 1]]; rlTicks.forEach(z => arr.push(x, y, z, x + d, y, z)); return lineSet(arr); })();
    // Body contouring stops about this far below the ground, so a part whose base lies there was cut
    // by it, not by geology (``onFloor``).
    const FLOOR_M = (S.core_depth_m != null && isFinite(S.core_depth_m)) ? S.core_depth_m : 0;
    // The floor is a reference, not where bodies stop, so the view says where they do.
    function floorNote() {
        return FLOOR_M > 0 ? format("A level floor at RL {0} under everything drawn. Each body is contoured down to its own model's core depth ({1} m below ground for this view's magnetic models); a part whose base is flat there was cut by that limit, not by geology.", FLOOR_RL.toFixed(0), FLOOR_M.toFixed(0))
            : format("A level floor at RL {0} under everything drawn. Each body is contoured down to its own model's core depth; a part whose base is flat there was cut by that limit, not by geology.", FLOOR_RL.toFixed(0));
    }
    // The floor is the box's bottom edge at its RL and its upright edges up to the ground grid's
    // corners, the corner the RL post stands on left to the post. A full grid of lines at the floor
    // repeated the ground grid's a kilometre lower, and in perspective the two sets never lie over
    // one another: the floor showed as a second, offset grid (the owner's report of 19 November
    // 2026). The ground grid's labels name the lines; the floor names its RL.
    function floorFrame(z) {
        const arr = [];
        const corners = [[GEXT[0], GEXT[1]], [GEXT[2], GEXT[1]], [GEXT[2], GEXT[3]], [GEXT[0], GEXT[3]]];
        corners.forEach(([x, y], i) => { const [nx, ny] = corners[(i + 1) % 4]; arr.push(x, y, z, nx, ny, z); if (!(rlPost && i === 0))
            arr.push(x, y, z, x, y, GZ(x, y)); });
        return lineSet(arr);
    }
    const floorGrid = localHole ? null : floorFrame(FLOOR_RL);
    let showFloor = true;
    // One dropper per measured part: a vertical line from its shallowest point up to the ground.
    const parts = [];
    S.bodies.forEach((bd, bi) => {
        if (bd.level_kind === 'absolute')
            return;
        (bd.parts || []).forEach(pt => {
            if (pt.top_elevation_m == null || pt.ground_elevation_m == null)
                return;
            parts.push({ body: bi, name: bd.name, colour: bd.colour, p: pt,
                size: (pt.strike_length_m || 0) * (pt.across_strike_width_m || 0) * (pt.vertical_extent_m || 0) });
        });
    });
    // Every part is listed in the table with its depth, but a dropper for each buries the model; rank
    // by size and mark the biggest few as the ones worth a dropper, any other drawn when its row is
    // picked.
    const ranked = parts.map((_p, i) => i).sort((a, b) => parts[b].size - parts[a].size);
    const LABELLED = 8;
    ranked.slice(0, LABELLED).forEach(i => { parts[i].major = true; });
    const dropVerts = [];
    parts.forEach(p => {
        dropVerts.push(p.p.top_easting_m, p.p.top_northing_m, p.p.top_elevation_m, p.p.top_easting_m, p.p.top_northing_m, p.p.ground_elevation_m);
    });
    const droppers = dropVerts.length ? lineSet(dropVerts) : null;
    const holes = (S.drillholes || []).map((h, i) => ({ h, z: h.z, d: h.depth_m, e1: h.e1, n1: h.n1, z1: h.z1, kind: h.kind || 'historical', path: drillLogData.paths[String(i)] || null, path_basis: drillLogData.path_basis[String(i)] || null }));
    function drillMesh(geometry, colour) {
        let { positions: P, normals: N, indices: I } = geometry, UV = geometry.uvs || null;
        if (!I.length)
            return null;
        const wide = P.length / 3 > 65535, indexed = !wide || gl.getExtension('OES_element_index_uint');
        if (!indexed) {
            const vertices = [], normals = [], uvs = [];
            for (const index of I) {
                vertices.push(...P.slice(index * 3, index * 3 + 3));
                normals.push(...N.slice(index * 3, index * 3 + 3));
                if (UV)
                    uvs.push(...UV.slice(index * 2, index * 2 + 2));
            }
            P = vertices;
            N = normals;
            if (UV)
                UV = uvs;
        }
        return { vb: positionBuffer(P), nb: buf(new Float32Array(N)), uvb: UV ? buf(new Float32Array(UV)) : null, ib: indexed ? buf(wide ? new Uint32Array(I) : new Uint16Array(I), gl.ELEMENT_ARRAY_BUFFER) : null, count: indexed ? I.length : P.length / 3, type: wide ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT, mode: gl.TRIANGLES, tri: true, colour };
    }
    // A tube is at least trace_minimum_px across however far off, a logged interval's sleeve two
    // pixels more, so it still shows around the trace.
    // Under three.js, which builds its own tubes, tracks and markers, the page builds no geometry: each
    // builder gives what three.js draws (DrillMesh's paths, shape and point) and no buffer.
    const threeDrill = (colour, made) => ({ vb: null, nb: null, ib: null, count: 0, type: 0, mode: 0, tri: true, colour, ...made });
    function holeMesh(list, colour, radius = drillStyle.radius_m, minimumPx = drillStyle.trace_minimum_px + (radius > drillStyle.radius_m ? 2 : 0)) {
        const paths = list.filter(o => o.path && o.path.length > 1).map(o => o.path);
        if (!ownGL)
            return paths.length ? threeDrill(colour, { drill: 1, radius, minimum_px: minimumPx, paths }) : null;
        const mesh = drillMesh(SceneDrillLogs.tubeGeometry(paths, radius, drillStyle.tube_sides), colour);
        if (mesh) {
            mesh.drill = 1;
            mesh.radius = radius;
            mesh.minimum_px = minimumPx;
        }
        return mesh;
    }
    function ribbonMesh(geometry, colour, hatch) {
        if (!ownGL)
            return geometry.indices.length ? threeDrill(colour, { drill: 2, hatch, shape: geometry }) : null;
        const mesh = drillMesh(geometry, colour);
        if (mesh) {
            mesh.drill = 2;
            mesh.hatch = hatch;
        }
        return mesh;
    }
    function pointMesh(point, colour) {
        if (!ownGL)
            return threeDrill(colour, { point });
        return drillMesh(SceneDrillLogs.pointGeometry(point, drillStyle.point_radius_m, drillStyle.sphere_theta_resolution, drillStyle.sphere_phi_resolution), colour);
    }
    // The drill holes switch (showHoles) shows every hole; each area's recorded holes have a switch
    // of their own (holeAreaOn), and so do its proposed holes (proposedAreaOn). The tubes and logs
    // drawn are rebuilt from the holes shown.
    const holeAreaOn = {}, proposedAreaOn = {};
    holes.forEach(o => { (o.kind === 'proposed' ? proposedAreaOn : holeAreaOn)[layerArea(o.h)] = true; });
    function holeAreaShown(i) { const o = holes[i]; return (o?.kind === 'proposed' ? proposedAreaOn : holeAreaOn)[layerArea(o?.h)] !== false; }
    const PROPOSED_CLASSES = { resource: 'Resource hole', exploration: 'Exploration hole', unclassed: 'Not classed' };
    const proposedKey = (p) => p?.hole_class || 'unclassed';
    const proposedSwatch = () => `<span class="sw" style="background:rgb(${drillStyle.planned_color.map(v => Math.round(v * 255)).join(',')})"></span>`;
    // Every proposed hole is drawn in the one planned colour, whatever its class, as a continuous
    // line along its planned path, a sleeve wider over its predicted target interval (a deposit-body
    // hole's over its stretch through its body), and wider where it is the best-ranked hole of its
    // drill calculation. The colour lies far from every other colour the view draws
    // (color_ramps.PROPOSED_HOLE_COLOUR), so it alone tells a planned hole from a drilled one; the
    // class is named in words, in the layer tree, the legend and the details.
    function proposedMeshes() {
        const paths = [], best = [], zones = [];
        holes.forEach((o, i) => {
            if (o.kind !== 'proposed' || !o.path || !holeAreaShown(i))
                return;
            const p = o.h.proposal;
            (p?.best ? best : paths).push(o.path);
            for (const zone of p?.intervals || [])
                if (zone.kind === 'target zone' || zone.kind === 'deposit body') {
                    const piece = SceneDrillLogs.along(o.path, zone.from_m, zone.to_m);
                    if (piece)
                        zones.push(piece);
                }
        });
        const colour = drillStyle.planned_color;
        return [holeMesh(paths.map(path => ({ path })), colour), holeMesh(best.map(path => ({ path })), colour, drillStyle.proposed_best_radius_m),
            holeMesh(zones.map(path => ({ path })), colour, drillStyle.proposed_target_radius_m, drillStyle.trace_minimum_px + 4)].filter((m) => !!m);
    }
    // A drilled hole is drawn in its campaign's colour: a historical hole, traced or a post on its
    // collar, in historical_color, a hole of the current drilling in actual_color.
    function recordedMeshes() {
        const shown = holes.filter((o, i) => o.kind !== 'proposed' && holeAreaShown(i));
        return [holeMesh(shown.filter(o => o.kind !== 'historical'), drillStyle.actual_color), holeMesh(shown.filter(o => o.kind === 'historical'), drillStyle.historical_color)].filter((m) => !!m);
    }
    // Whether recorded holes are drawn: under three.js, whether one has a trace.
    let histMeshes = recordedMeshes(), propMeshes = proposedMeshes();
    const holeBuf = (ownGL ? histMeshes.length > 0 : holes.some(o => o.kind !== 'proposed' && (o.path?.length ?? 0) > 1)) ? true : null;
    let showHoles = true;
    const drillLogs = SceneDrillLogs.create(drillLogData, S, holeMesh, ownGL ? gl : null, pointMesh, drillStyle, holeAreaShown, ribbonMesh);
    // Each stretch of a hole inside a deposit-hypothesis body (scene_deposits.hole_crossings): a
    // sleeve as wide as a proposed hole's target interval, in the body's fill as it is drawn, drawn
    // while the body, solid, and the hole are shown (drawCrossings): through a body drawn
    // see-through the hole itself shows. A stretch whose body the page lacks is not drawn.
    const hexColour = (hex) => [1, 3, 5].map(k => parseInt(hex.slice(k, k + 2), 16) / 255);
    const crossings = holes.flatMap((o, i) => (o.h.deposit_crossings || []).map(c => {
        const body = nodeIndex.get(c.node_id), piece = o.path ? SceneDrillLogs.along(o.path, c.from_m, c.to_m) : null;
        return { c, hole: i, body: body ?? -1, placed: !!piece && body !== undefined, mesh: piece && body !== undefined ? holeMesh([{ path: piece }], hexColour(c.colour), drillStyle.proposed_target_radius_m, drillStyle.trace_minimum_px + 4) : null };
    })).filter(x => ownGL ? x.mesh : x.placed);
    const crossingShown = (x) => showHoles && visible[x.body] && bodyOpacity(x.body) >= 1 && holeAreaShown(x.hole);
    // Where the camera was when the drill symbols were last drawn, which picking places them by.
    let drillView = null;
    function rebuildHoles() {
        for (const mesh of [...histMeshes, ...propMeshes])
            if (mesh && !contextLost)
                for (const buffer of [mesh.vb, mesh.nb, mesh.ib, mesh.uvb])
                    if (buffer)
                        gl.deleteBuffer(buffer);
        histMeshes = recordedMeshes();
        propMeshes = proposedMeshes();
        drillLogs.refresh();
        if (inspector)
            inspector.setIntervals(drillLogs.picks);
    }
    const ARROW_M = 150;
    // Magnetisation direction: one arrow per part of the vector model, from the centroid along the
    // part's mean magnetisation (inclination down-positive), with a small head; induced bodies point
    // along the inducing field; remanence may point along or across it.
    const arrowVerts = [];
    parts.forEach(p => {
        const q = p.p;
        p.arrowOk = q.mean_inclination_deg != null && q.mean_declination_deg != null && q.centroid_elevation_m != null;
        if (!p.arrowOk)
            return;
        const inc = q.mean_inclination_deg * Math.PI / 180, dec = q.mean_declination_deg * Math.PI / 180;
        const L = ARROW_M;
        const dx = Math.cos(inc) * Math.sin(dec) * L, dy = Math.cos(inc) * Math.cos(dec) * L, dz = -Math.sin(inc) * L;
        const cx = q.centroid_easting_m, cy = q.centroid_northing_m, cz = q.centroid_elevation_m;
        const tx = cx + dx, ty = cy + dy, tz = cz + dz;
        const hx = cx + dx * 0.8, hy = cy + dy * 0.8, hz = cz + dz * 0.8;
        const s = L * 0.08;
        arrowVerts.push(cx, cy, cz, tx, ty, tz, tx, ty, tz, hx + s, hy, hz, tx, ty, tz, hx - s, hy, hz);
    });
    const arrows = arrowVerts.length ? lineSet(arrowVerts) : null;
    let showArrows = false;
    let selected = -1;
    let currentMvp = null, viewW = 1, viewH = 1;
    function mulVec(m, v) { const o = [0, 0, 0, 0]; for (let i = 0; i < 4; i++) {
        let s = 0;
        for (let j = 0; j < 4; j++)
            s += m[j * 4 + i] * v[j];
        o[i] = s;
    } return o; }
    function project(e, n, z) {
        if (!currentMvp)
            return null;
        const c = mulVec(currentMvp, [e - O[0], n - O[1], (z - O[2]) * vexag, 1]);
        if (c[3] <= 0)
            return null;
        return { x: (c[0] / c[3] * 0.5 + 0.5) * viewW, y: (1 - (c[1] / c[3] * 0.5 + 0.5)) * viewH };
    }
    function fmt(v, d) { return v == null || !isFinite(v) ? '-' : v.toFixed(d === undefined ? 0 : d); }
    // The corners of the box everything is drawn in, the ground grid's and the floor's included,
    // scene-relative in displayed metres.
    function sceneCorners() {
        const x0 = Math.min(B.emin, GEXT[0]) - O[0], x1 = Math.max(B.emax, GEXT[2]) - O[0], y0 = Math.min(B.nmin, GEXT[1]) - O[1], y1 = Math.max(B.nmax, GEXT[3]) - O[1];
        const z0 = (Math.min(B.zmin, FLOOR_RL) - O[2]) * vexag, z1 = (Math.max(B.zmax, RL_TOP) - O[2]) * vexag, out = [];
        for (const x of [x0, x1])
            for (const y of [y0, y1])
                for (const z of [z0, z1])
                    out.push([x, y, z]);
        return out;
    }
    function mat4() { return new Float32Array(16); }
    // A perspective whose middle is drawn ``shift`` (normalised device coordinates) off the screen's.
    function persp(fov, asp, near, far, shift = [0, 0]) { const f = 1 / Math.tan(fov / 2), m = mat4(); m[0] = f / asp; m[5] = f; m[8] = -shift[0]; m[9] = -shift[1]; m[10] = (far + near) / (near - far); m[11] = -1; m[14] = 2 * far * near / (near - far); return m; }
    function mul(a, b) { const o = mat4(); for (let i = 0; i < 4; i++)
        for (let j = 0; j < 4; j++) {
            let s = 0;
            for (let k = 0; k < 4; k++)
                s += a[k * 4 + j] * b[i * 4 + k];
            o[i * 4 + j] = s;
        } return o; }
    // The view is drawn at the screen's own pixels (devicePixelRatio), never fewer, moving or still: a
    // canvas sized in CSS pixels is stretched, and soft, on a screen scaled above 100 % (the owner's
    // decision of 3 December 2026 that nothing be drawn at a lower resolution).
    // The camera of the frame about to be drawn, which picking and the labels then follow.
    function viewFrame() {
        const cssW = canvas.clientWidth, cssH = canvas.clientHeight;
        // The eye is the view's translation turned back by its rotation (the view is a rigid motion).
        const view = camera.view(), t = [view[12], view[13], view[14]], eye = [0, 1, 2].map(j => -(view[j * 4] * t[0] + view[j * 4 + 1] * t[1] + view[j * 4 + 2] * t[2]));
        // Near and far span the drawn scene as seen from the eye (``SceneCamera.depthRange``).
        const { near, far } = SceneCamera.depthRange(eye, sceneCorners(), camera.distance);
        const proj = persp(camera.fov, cssW / cssH, near, far, camera.shift), mvp = mul(proj, view);
        currentMvp = mvp;
        viewW = cssW;
        viewH = cssH;
        followLegendView();
        drillView = { eye, right: [view[0], view[4], view[8]], pxm: 2 * Math.tan(camera.fov / 2) / Math.max(1, cssH), vexag };
        return { view, eye, near, far, proj, mvp, drill: drillView };
    }
    function draw() {
        syncCertainty();
        syncIsolation();
        if (engineName === 'three') {
            drawThree();
            return;
        }
        if (contextLost || applyingRestoredState || switchingArea || gl.isContextLost())
            return;
        syncSurfaceTexture();
        syncTexturedTextures();
        syncBodies();
        trenchCut();
        sceneRevision++;
        if (inspector)
            inspector.changed();
        gl.useProgram(prog);
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        const cssW = canvas.clientWidth, cssH = canvas.clientHeight, density = window.devicePixelRatio || 1, w = Math.round(cssW * density), h = Math.round(cssH * density);
        if (canvas.width !== w || canvas.height !== h) {
            canvas.width = w;
            canvas.height = h;
        }
        gl.stencilMask(0xff);
        transparency.begin(w, h);
        backdrop.draw();
        gl.useProgram(prog);
        const { view, near, far, proj, mvp } = viewFrame();
        // Whether a shell's surface lies wholly outside the view: every corner of its box beyond one
        // side of the view, widened by a glow halo's width and two pixels, or beyond its near or far
        // plane. The graphics card would clip every triangle of such a surface and draw no pixel of it,
        // so it is not drawn, and the picture is the same.
        const reach = [1 + 2 * (HALO_PX + 2) / Math.max(1, cssW), 1 + 2 * (HALO_PX + 2) / Math.max(1, cssH), 1];
        const offScreen = (box) => {
            if (!box)
                return false;
            const corners = [];
            for (const x of [box[0], box[3]])
                for (const y of [box[1], box[4]])
                    for (const z of [box[2], box[5]]) {
                        const p = [x - O[0], y - O[1], (z - O[2]) * vexag];
                        corners.push([0, 1, 2, 3].map(r => mvp[r] * p[0] + mvp[4 + r] * p[1] + mvp[8 + r] * p[2] + mvp[12 + r]));
                    }
            return [0, 1, 2].some(k => corners.every(c => c[k] < -reach[k] * c[3]) || corners.every(c => c[k] > reach[k] * c[3]));
        };
        SceneDrillLogs.applyView(gl, DRILL, drillView);
        gl.uniform1i(U.rim, 0);
        gl.uniform1i(U.hatch, 0);
        gl.uniformMatrix4fv(U.mvp, false, mvp);
        gl.uniformMatrix3fv(U.nm, false, new Float32Array([view[0], view[1], view[2], view[4], view[5], view[6], view[8], view[9], view[10]]));
        gl.uniform1f(U.vex, vexag);
        gl.uniform3f(U.org, 0, 0, 0);
        gl.uniform1i(U.unlit, 0);
        gl.uniform1i(U.lit, 0);
        SceneTools.applyClip(gl, CLIP, clip);
        // The world's up in view space (the view's third column), which the sky and ground light by,
        // and its east and north (the first two), which the dots of a part beyond the depth of
        // investigation are laid out by.
        gl.uniform3f(U.up, view[8], view[9], view[10]);
        gl.uniform3f(U.east, view[0], view[1], view[2]);
        gl.uniform3f(U.north, view[4], view[5], view[6]);
        gl.uniformMatrix4fv(U.mv, false, new Float32Array(view));
        // The relief's sun turned into view space, as the normals are.
        gl.uniform3f(U.sun, ...[0, 1, 2].map(i => view[i] * GROUND_SUN[0] + view[4 + i] * GROUND_SUN[1] + view[8 + i] * GROUND_SUN[2]));
        // The ground (its image over the grey relief, or the relief alone) is drawn at the ground
        // opacity where nothing else is drawn on the same pixel, and over the shells, sections,
        // surfaces and holes beneath it at the ground opacity over solids times the ground opacity, so
        // they show through it even at full opacity while the rest of the ground reads in its own
        // colours. At 0 no ground is drawn. The stencil marks every pixel something other than the
        // ground is drawn at, as it is drawn; the ground over the marked pixels is drawn with the other
        // see-through surfaces, the ground over the rest after them. At full opacity that rest is
        // opaque and hides the lines beneath it (the floor's, the MVI arrows); below it, it is laid over
        // everything drawn before it, those lines included (seeThrough, after the lines). A device
        // without blended transparency draws the ground opaque at full opacity and, below it, see-through
        // at the ground opacity over everything.
        const ground = drawnGround(), groundOn = !!ground, seeThrough = groundOn && groundOpacity < 1, xray = transparency.supported && groundOn;
        // The stencil's bits: MARKED where something other than the ground is drawn, HALO where a
        // glowing body's halo faces the eye unhidden by any solid in front of it, GLOWING where the body
        // itself is drawn; each pass writes its own bit alone.
        const stencil = transparency.supported;
        const mark = () => { if (!stencil)
            return; gl.enable(gl.STENCIL_TEST); gl.stencilFunc(gl.ALWAYS, MARKED, 0xff); gl.stencilOp(gl.KEEP, gl.KEEP, gl.REPLACE); gl.stencilMask(MARKED); };
        function drawGround(alpha) {
            if (!ground)
                return;
            applyCut();
            valueDrapeGL.bind(ground.tex ? surfaceIndex : -1);
            const { shape, tex, pad, edge } = ground, ex = shape.extent;
            gl.uniform1i(U.useTex, tex ? 1 : 0);
            gl.uniform4f(U.col, 0, 0, 0, 0);
            gl.uniform1i(U.unlit, shadeDrapes ? 0 : 1);
            gl.uniform1i(U.ground, (shape.cells ? 1 : -1) * (edge ? 2 : 1));
            gl.activeTexture(gl.TEXTURE0);
            gl.bindTexture(gl.TEXTURE_2D, tex);
            gl.uniform1i(U.tex, 0);
            gl.uniform1f(U.alpha, alpha);
            gl.uniform4f(U.box, ex[0] - O[0], ex[1] - O[1], ex[2] - O[0], ex[3] - O[1]);
            gl.uniform2f(U.pad, pad[0], pad[1]);
            gl.bindBuffer(gl.ARRAY_BUFFER, shape.vb);
            gl.enableVertexAttribArray(A.p);
            gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0);
            gl.bindBuffer(gl.ARRAY_BUFFER, shape.nb);
            gl.enableVertexAttribArray(A.n);
            gl.vertexAttribPointer(A.n, 3, gl.FLOAT, false, 0, 0);
            gl.disableVertexAttribArray(A.uv);
            gl.vertexAttrib2f(A.uv, 0, 0);
            gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, shape.ib);
            gl.drawElements(gl.TRIANGLES, shape.count, shape.type, 0);
            gl.uniform4f(U.box, 0, 0, 0, 0);
            gl.uniform2f(U.pad, 0, 0);
            gl.uniform1i(U.unlit, 0);
            gl.uniform1i(U.ground, 0);
        }
        // Traces and logged sleeves are drawn flat in their colours with a dark rim, the traces neon
        // whatever log is shown; the pXRF tracks flat beside them, unconverted readings hatched.
        // A hole's stretches inside the deposit bodies shown are drawn through the bodies' surfaces,
        // since a body is opaque and a stretch lies inside it: untested for depth, only where a solid
        // marked the stencil, so a stretch shows where its body shows (through the see-through ground
        // as the body does) and not where the opaque ground covers it. Without the stencil they are
        // tested for depth as the traces are. Their dark rim sets them apart from their body's glow.
        function drawCrossings() {
            const shown = crossings.filter(crossingShown);
            if (!shown.length)
                return;
            if (stencil) {
                gl.enable(gl.STENCIL_TEST);
                gl.stencilFunc(gl.EQUAL, MARKED, MARKED);
                gl.stencilOp(gl.KEEP, gl.KEEP, gl.KEEP);
                gl.stencilMask(0);
                gl.disable(gl.DEPTH_TEST);
            }
            gl.uniform1i(U.useTex, 0);
            gl.uniform1f(U.alpha, 1.0);
            gl.uniform1i(U.unlit, 1);
            gl.uniform1i(U.rim, 1);
            const halo = drillStyle.trace_halo_color;
            gl.uniform3f(U.halo, halo[0], halo[1], halo[2]);
            for (const { mesh, body } of shown) {
                const m = mesh, c = meshes[body].colour;
                SceneDrillLogs.applyMesh(gl, DRILL, m, drillStyle);
                gl.uniform4f(U.col, c[0], c[1], c[2], 1);
                gl.bindBuffer(gl.ARRAY_BUFFER, m.vb);
                gl.enableVertexAttribArray(A.p);
                gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0);
                gl.bindBuffer(gl.ARRAY_BUFFER, m.nb);
                gl.enableVertexAttribArray(A.n);
                gl.vertexAttribPointer(A.n, 3, gl.FLOAT, false, 0, 0);
                if (m.uvb) {
                    gl.bindBuffer(gl.ARRAY_BUFFER, m.uvb);
                    gl.enableVertexAttribArray(A.uv);
                    gl.vertexAttribPointer(A.uv, 2, gl.FLOAT, false, 0, 0);
                }
                if (m.ib) {
                    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, m.ib);
                    gl.drawElements(m.mode, m.count, m.type, 0);
                }
                else
                    gl.drawArrays(m.mode, 0, m.count);
            }
            gl.disableVertexAttribArray(A.uv);
            gl.vertexAttrib2f(A.uv, 0, 0);
            gl.disableVertexAttribArray(A.n);
            gl.vertexAttrib3f(A.n, 0, 0, 1);
            gl.uniform1i(U.rim, 0);
            gl.uniform1i(U.unlit, 0);
            SceneDrillLogs.applyView(gl, DRILL, drillView);
            if (stencil) {
                gl.enable(gl.DEPTH_TEST);
                gl.disable(gl.STENCIL_TEST);
                gl.stencilMask(0xff);
            }
        }
        function drawHoles() {
            if (!showHoles)
                return;
            const drawDrill = (m) => {
                gl.bindBuffer(gl.ARRAY_BUFFER, m.vb);
                gl.enableVertexAttribArray(A.p);
                gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0);
                gl.bindBuffer(gl.ARRAY_BUFFER, m.nb);
                gl.enableVertexAttribArray(A.n);
                gl.vertexAttribPointer(A.n, 3, gl.FLOAT, false, 0, 0);
                if (m.uvb) {
                    gl.bindBuffer(gl.ARRAY_BUFFER, m.uvb);
                    gl.enableVertexAttribArray(A.uv);
                    gl.vertexAttribPointer(A.uv, 2, gl.FLOAT, false, 0, 0);
                }
                else {
                    gl.disableVertexAttribArray(A.uv);
                    gl.vertexAttrib2f(A.uv, 0, 0);
                }
                if (m.ib) {
                    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, m.ib);
                    gl.drawElements(m.mode, m.count, m.type, 0);
                }
                else
                    gl.drawArrays(m.mode, 0, m.count);
                gl.disableVertexAttribArray(A.uv);
                gl.vertexAttrib2f(A.uv, 0, 0);
                gl.disableVertexAttribArray(A.n);
                gl.vertexAttrib3f(A.n, 0, 0, 1);
            };
            gl.uniform1i(U.useTex, 0);
            gl.uniform1f(U.alpha, 1.0);
            gl.uniform1i(U.unlit, 1);
            const halo = drillStyle.trace_halo_color, stripes = drillStyle.hatch_color;
            gl.uniform3f(U.halo, halo[0], halo[1], halo[2]);
            gl.uniform3f(U.hatchCol, stripes[0], stripes[1], stripes[2]);
            [...histMeshes, ...propMeshes, ...drillLogs.meshes].forEach(m => { if (!m)
                return; gl.depthFunc(histMeshes.includes(m) || propMeshes.includes(m) ? gl.LESS : gl.LEQUAL); SceneDrillLogs.applyMesh(gl, DRILL, m, drillStyle); gl.uniform1i(U.rim, m.drill === 1 ? 1 : 0); gl.uniform1i(U.unlit, m.drill ? 1 : 0); gl.uniform4f(U.col, m.colour[0], m.colour[1], m.colour[2], 1); drawDrill(m); });
            gl.depthFunc(gl.LEQUAL);
            gl.uniform1i(U.rim, 0);
            drillLogs.trackMeshes.forEach(m => { if (!m)
                return; SceneDrillLogs.applyMesh(gl, DRILL, m, drillStyle); gl.uniform1i(U.hatch, m.hatch ? 1 : 0); gl.uniform4f(U.col, m.colour[0], m.colour[1], m.colour[2], 1); drawDrill(m); });
            gl.uniform1i(U.hatch, 0);
            gl.uniform1i(U.unlit, 0);
            SceneDrillLogs.applyView(gl, DRILL, drillView);
        }
        function drawMesh(m, alpha, g = m) { if (!g.count)
            return; gl.uniform1i(U.useTex, 0); gl.uniform4f(U.col, m.colour[0], m.colour[1], m.colour[2], 1); gl.uniform1f(U.alpha, alpha); gl.bindBuffer(gl.ARRAY_BUFFER, g.vb); gl.enableVertexAttribArray(A.p); gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0); gl.bindBuffer(gl.ARRAY_BUFFER, g.nb); gl.enableVertexAttribArray(A.n); gl.vertexAttribPointer(A.n, 3, gl.FLOAT, false, 0, 0); gl.disableVertexAttribArray(A.uv); gl.vertexAttrib2f(A.uv, 0, 0); gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, g.ib); if (!offScreen(g.cullBox))
            gl.drawElements(gl.TRIANGLES, g.count, g.type, 0); }
        const solid = drawnBody;
        // Bodies and geological surfaces take the shaded light (SceneShading: key, sky and ground in
        // linear colour), matte, and the bodies their quantity's stripes; outlines and grid lines keep
        // the plain light. The solid bodies drawn are kept, for the ambient occlusion to draw again.
        const solidsDrawn = [];
        // A shell's part beyond its depth of investigation, dotted, is drawn after its solid and
        // behind every body (2 GROUND_RANK less its shell's rank), so where it meets its solid at the
        // depth of investigation, or another inversion's solid, the solid is drawn there.
        const stippling = (on) => gl.uniform4f(U.stipple, on ? 1 : 0, drillView.pxm, vexag, STIPPLE_PX);
        // A glowing deposit body is lit as every body is and whitened by its glow, its pixels marked
        // GLOWING too.
        const drawBody = (m, alpha, i) => {
            behind(GROUND_RANK - BODY_RANK[i]);
            const g = alpha >= 1 ? glowOf(i) : 0, opaque = alpha >= 1;
            gl.uniform1i(U.lit, 1);
            if (g > 0) {
                gl.uniform3f(U.glow, g, 0, m.outward ?? 1);
                if (stencil && opaque) {
                    gl.stencilFunc(gl.ALWAYS, MARKED | GLOWING, 0xff);
                    gl.stencilMask(MARKED | GLOWING);
                }
            }
            if (opaque && solid(m).count)
                solidsDrawn.push([m, solid(m)]);
            gl.uniform1i(U.stripes, m.stripes ? 1 : 0);
            drawMesh(m, alpha, solid(m));
            if (beyondShown(i)) {
                behind(2 * GROUND_RANK - BODY_RANK[i]);
                if (opaque)
                    solidsDrawn.push([m, m.beyond]);
                stippling(true);
                drawMesh(m, alpha, m.beyond);
                stippling(false);
            }
            gl.uniform1i(U.stripes, 0);
            gl.uniform1i(U.lit, 0);
            if (g > 0) {
                gl.uniform3f(U.glow, 0, 0, 0);
                if (opaque)
                    mark();
            }
            behind(0);
        };
        // The halos of the glowing bodies shown, drawn where the stencil allows (the glow pass below).
        const halos = stencil ? meshes.map((m, i) => ({ m, i, g: visible[i] && bodyOpacity(i) >= 1 ? glowOf(i) : 0 })).filter(h => h.g > 0 && h.m.count) : [];
        const drawHalo = (h, alpha) => {
            const out = h.m.outward ?? 1;
            gl.uniform1f(U.inflate, HALO_PX * out);
            gl.uniform3f(U.glow, h.g, 1, out);
            gl.uniform1i(U.unlit, 1);
            drawMesh(h.m, alpha, solid(h.m));
            gl.uniform1f(U.inflate, 0);
            gl.uniform3f(U.glow, 0, 0, 0);
            gl.uniform1i(U.unlit, 0);
        };
        gl.uniform1i(transparencyPass, 0);
        gl.disable(gl.BLEND);
        gl.depthMask(true);
        mark();
        meshes.forEach((m, i) => { if (visible[i] && bodyOpacity(i) >= 1 && !ghostBody(i))
            drawBody(m, 1, i); });
        // The geological surfaces are solid, as everything is but by the reader's choice; only a ghost
        // of one, while another layer is isolated, is drawn see-through.
        gl.uniform1i(U.lit, 1);
        geoMeshes.forEach((m, i) => { if (geoVisible[i] && !ghostGeology(i))
            drawMesh(m, 1); });
        gl.uniform1i(U.lit, 0);
        // Where each halo faces the eye with no solid in front of it, the stencil is marked HALO; the
        // halo is drawn there after the ground, so it lies over the ground around a body beneath it as
        // the body shows through the ground, and never over a solid nearer the eye.
        if (halos.length) {
            gl.stencilFunc(gl.ALWAYS, HALO, 0xff);
            gl.stencilMask(HALO);
            gl.colorMask(false, false, false, false);
            gl.depthMask(false);
            halos.forEach(h => drawHalo(h, 1));
            gl.colorMask(true, true, true, true);
            gl.depthMask(true);
            mark();
        }
        // The solids' ambient occlusion and outlines (SceneOcclusion), read from the depth they alone
        // have written so far: no ground, section, hole or line is darkened by it. Their edges are
        // then smoothed (SceneTransparency antialias), before any line is drawn that it would blur.
        if (solidsDrawn.length) {
            occlusion.apply({ proj, near, far, distance: camera.distance, width: w, height: h }, () => solidsDrawn.forEach(([m, g]) => drawMesh(m, 1, g)));
            transparency.antialias();
        }
        const drawTextured = (m) => { if (!texturedVisible[m.toggle] || !m.tex || !m.count)
            return; gl.uniform1i(U.useTex, 1); gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, m.tex); gl.uniform1i(U.tex, 0); gl.uniform1f(U.alpha, m.alpha); gl.bindBuffer(gl.ARRAY_BUFFER, m.vb); gl.enableVertexAttribArray(A.p); gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0); gl.bindBuffer(gl.ARRAY_BUFFER, m.nb); gl.enableVertexAttribArray(A.n); gl.vertexAttribPointer(A.n, 3, gl.FLOAT, false, 0, 0); gl.bindBuffer(gl.ARRAY_BUFFER, m.uvb); gl.enableVertexAttribArray(A.uv); gl.vertexAttribPointer(A.uv, 2, gl.FLOAT, false, 0, 0); gl.uniform2f(U.pad, m.pad[0], m.pad[1]); gl.uniform2f(U.marker, m.marker, MARKER_PX); gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, m.ib); gl.drawElements(gl.TRIANGLES, m.count, m.type, 0); gl.uniform2f(U.pad, 0, 0); gl.uniform2f(U.marker, 0, 0); };
        // A dug trench is drawn opaque and only from inside, its faces wound to face into the channel:
        // seen through the translucent ground its near wall would otherwise cover the cut it bounds,
        // and blended with the far wall each pixel would take a colour no logged rock has. It marks no
        // pixel for the see-through ground: the ground is cut open over it, and where the ground in
        // front hides part of it, as the near lip hides the foot of the far wall, that ground is opaque.
        if (textured.some(m => isTrench(m) && texturedVisible[m.toggle])) {
            gl.stencilMask(0);
            gl.enable(gl.CULL_FACE);
            gl.cullFace(gl.BACK);
            textured.forEach(m => { if (isTrench(m)) {
                gl.uniform1i(U.unlit, isProposedTrench(m) ? 0 : 1);
                drawTextured(m);
            } });
            gl.uniform1i(U.unlit, 0);
            gl.disable(gl.CULL_FACE);
            gl.disableVertexAttribArray(A.uv);
            gl.vertexAttrib2f(A.uv, 0, 0);
            gl.stencilMask(stencil ? MARKED : 0xff);
        }
        if (showOutlines)
            OUTLINES.draw(meshes.filter((m, i) => visible[i] && !ghostBody(i) && m.geometry === 'ready').map(outlineOf), { proj, mv: view, vexag, clip });
        // The blend composes its passes over the opaque ones untested, so the stencil is on only
        // while each pass draws.
        gl.disable(gl.STENCIL_TEST);
        transparency.blend(pass => {
            gl.uniform1i(transparencyPass, pass);
            mark();
            meshes.forEach((m, i) => { const alpha = ghostBody(i) ? GHOST_ALPHA : bodyOpacity(i); if (visible[i] && alpha < 1)
                drawBody(m, alpha, i); });
            gl.uniform1i(U.lit, 1);
            geoMeshes.forEach((m, i) => { if (geoVisible[i] && ghostGeology(i))
                drawMesh(m, GHOST_ALPHA); });
            gl.uniform1i(U.lit, 0);
            // Sections and sample points keep the colours of their images: no shading.
            gl.uniform1i(U.unlit, 1);
            textured.forEach(m => { if (!isTrench(m))
                drawTextured(m); });
            gl.uniform1i(U.unlit, 0);
            gl.disableVertexAttribArray(A.uv);
            gl.vertexAttrib2f(A.uv, 0, 0);
            // The see-through ground last, over the pixels the stencil marks; without blended
            // transparency, the opaque ground everywhere.
            if (xray) {
                gl.stencilFunc(gl.EQUAL, MARKED, MARKED);
                gl.stencilOp(gl.KEEP, gl.KEEP, gl.KEEP);
                drawGround(groundOverSolids * groundOpacity);
            }
            else if (!seeThrough)
                drawGround(1);
            gl.disable(gl.STENCIL_TEST);
        });
        // The holes are drawn over everything later, so their pixels are marked first and left to them;
        // the opaque ground then covers every pixel nothing marked, a little behind its own depth so
        // the lines laid on it stay in front.
        if (xray) {
            mark();
            gl.colorMask(false, false, false, false);
            gl.depthMask(false);
            drawHoles();
            gl.depthFunc(gl.LESS);
            gl.colorMask(true, true, true, true);
            gl.depthMask(true);
            if (!seeThrough) {
                gl.stencilFunc(gl.EQUAL, 0, MARKED);
                gl.stencilOp(gl.KEEP, gl.KEEP, gl.KEEP);
                gl.uniform1i(transparencyPass, 3);
                gl.disable(gl.BLEND);
                gl.enable(gl.POLYGON_OFFSET_FILL);
                gl.polygonOffset(1, 1);
                drawGround(1);
                gl.disable(gl.POLYGON_OFFSET_FILL);
            }
            gl.disable(gl.STENCIL_TEST);
        }
        // The halos, added to the picture where they face the eye outside their bodies, untested for
        // depth: the stencil has already left out what lies in front of them. They are added after the
        // ground: here where the ground is opaque, after the see-through ground (below) where it is not.
        const drawHalos = () => {
            if (!halos.length)
                return;
            gl.enable(gl.STENCIL_TEST);
            gl.stencilFunc(gl.EQUAL, HALO, HALO | GLOWING);
            gl.stencilOp(gl.KEEP, gl.KEEP, gl.KEEP);
            gl.stencilMask(0);
            gl.uniform1i(transparencyPass, 0);
            gl.disable(gl.DEPTH_TEST);
            gl.depthMask(false);
            gl.enable(gl.BLEND);
            gl.blendFunc(gl.SRC_ALPHA, gl.ONE);
            halos.forEach(h => drawHalo(h, HALO_ALPHA));
            gl.enable(gl.DEPTH_TEST);
            gl.depthMask(true);
            gl.disable(gl.STENCIL_TEST);
            gl.stencilMask(0xff);
        };
        if (!seeThrough)
            drawHalos();
        gl.uniform1i(transparencyPass, 0);
        gl.depthMask(true);
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
        gl.uniform1i(U.useTex, 0);
        gl.uniform4f(U.col, 0.95, 0.2, 0.2, 1);
        gl.uniform1f(U.alpha, 1.0);
        gl.disableVertexAttribArray(A.n);
        gl.vertexAttrib3f(A.n, 0, 0, 1);
        if (showBoundary)
            lines.forEach(l => { gl.bindBuffer(gl.ARRAY_BUFFER, l.vb); gl.enableVertexAttribArray(A.p); gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0); gl.drawArrays(gl.LINE_STRIP, 0, l.count); });
        // A trench's rim, widened and lifted on the screen (trenchCut), unlit in its outline colour.
        if (rims.length) {
            gl.uniform1f(U.alpha, 1);
            gl.uniform1i(U.unlit, 1);
            rims.forEach(r => {
                gl.uniform4f(U.col, r.col[0], r.col[1], r.col[2], 1);
                SceneDrillLogs.applyMesh(gl, DRILL, r, drillStyle);
                gl.bindBuffer(gl.ARRAY_BUFFER, r.vb);
                gl.enableVertexAttribArray(A.p);
                gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0);
                gl.bindBuffer(gl.ARRAY_BUFFER, r.nb);
                gl.enableVertexAttribArray(A.n);
                gl.vertexAttribPointer(A.n, 3, gl.FLOAT, false, 0, 0);
                gl.bindBuffer(gl.ARRAY_BUFFER, r.uvb);
                gl.enableVertexAttribArray(A.uv);
                gl.vertexAttribPointer(A.uv, 2, gl.FLOAT, false, 0, 0);
                gl.drawArrays(gl.TRIANGLES, 0, r.count);
            });
            gl.uniform1i(U.unlit, 0);
            gl.disableVertexAttribArray(A.uv);
            gl.vertexAttrib2f(A.uv, 0, 0);
            gl.disableVertexAttribArray(A.n);
            gl.vertexAttrib3f(A.n, 0, 0, 1);
            SceneDrillLogs.applyView(gl, DRILL, drillView);
        }
        // A dotted outline is widened on the screen and drawn in dots (dottedRibbon), unlit, so its dots
        // are its legend's colour from every side.
        {
            gl.uniform1f(U.alpha, 0.95);
            overlayBufs.forEach(l => {
                if (!overlayVisible[l.ov] || valueDrape.covers(S.overlays?.[l.ov], ground ? surfaceIndex : -1))
                    return;
                gl.uniform4f(U.col, l.col[0], l.col[1], l.col[2], 1);
                gl.bindBuffer(gl.ARRAY_BUFFER, l.vb);
                gl.enableVertexAttribArray(A.p);
                gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0);
                if (l.drill) {
                    SceneDrillLogs.applyMesh(gl, DRILL, l, drillStyle);
                    gl.bindBuffer(gl.ARRAY_BUFFER, l.nb);
                    gl.enableVertexAttribArray(A.n);
                    gl.vertexAttribPointer(A.n, 3, gl.FLOAT, false, 0, 0);
                    gl.bindBuffer(gl.ARRAY_BUFFER, l.uvb);
                    gl.enableVertexAttribArray(A.uv);
                    gl.vertexAttribPointer(A.uv, 2, gl.FLOAT, false, 0, 0);
                    gl.uniform3f(U.dots, DOT_PX, DOT_SPACING_PX, drillView.pxm);
                    gl.uniform1i(U.unlit, 1);
                }
                gl.drawArrays(l.tri ? gl.TRIANGLES : gl.LINE_STRIP, 0, l.count);
                if (l.drill) {
                    gl.uniform3f(U.dots, 0, 0, 0);
                    gl.uniform1i(U.unlit, 0);
                    gl.disableVertexAttribArray(A.uv);
                    gl.vertexAttrib2f(A.uv, 0, 0);
                    gl.disableVertexAttribArray(A.n);
                    gl.vertexAttrib3f(A.n, 0, 0, 1);
                    SceneDrillLogs.applyView(gl, DRILL, drillView);
                }
            });
        }
        const frameLine = (lines) => { gl.uniform4f(U.col, ...lines.colour, 1); gl.uniform1f(U.alpha, lines.alpha); };
        if (showGround) {
            frameLine(FRAME_LINES.grid);
            gl.bindBuffer(gl.ARRAY_BUFFER, groundGrid.vb);
            gl.enableVertexAttribArray(A.p);
            gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0);
            gl.drawArrays(gl.LINES, 0, groundGrid.count);
            if (rlPost) {
                gl.bindBuffer(gl.ARRAY_BUFFER, rlPost.vb);
                gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0);
                gl.drawArrays(gl.LINES, 0, rlPost.count);
            }
        }
        if (floorGrid && showFloor) {
            frameLine(FRAME_LINES.floor);
            gl.bindBuffer(gl.ARRAY_BUFFER, floorGrid.vb);
            gl.enableVertexAttribArray(A.p);
            gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0);
            gl.drawArrays(gl.LINES, 0, floorGrid.count);
        }
        if (arrows && showArrows) {
            frameLine(FRAME_LINES.arrows);
            gl.bindBuffer(gl.ARRAY_BUFFER, arrows.vb);
            gl.enableVertexAttribArray(A.p);
            gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0);
            gl.drawArrays(gl.LINES, 0, arrows.count);
        }
        if (droppers && showDepths) {
            frameLine(FRAME_LINES.droppers);
            gl.bindBuffer(gl.ARRAY_BUFFER, droppers.vb);
            gl.enableVertexAttribArray(A.p);
            gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0);
            parts.forEach((p, i) => { if (shown(p, i))
                gl.drawArrays(gl.LINES, i * 2, 2); });
        }
        // Below full opacity the ground over the pixels nothing marked is laid at the ground opacity
        // over everything drawn so far, a little behind its own depth so the lines laid on it stay in
        // front and the lines beneath it are faded as the solids are. Its depth goes first, alone, so
        // that where a ridge hides a valley only the ridge is laid over what lies behind.
        if (seeThrough) {
            if (xray) {
                gl.enable(gl.STENCIL_TEST);
                gl.stencilFunc(gl.EQUAL, 0, MARKED);
                gl.stencilOp(gl.KEEP, gl.KEEP, gl.KEEP);
                gl.stencilMask(0);
            }
            gl.uniform1i(transparencyPass, 0);
            gl.enable(gl.POLYGON_OFFSET_FILL);
            gl.polygonOffset(1, 1);
            gl.disable(gl.BLEND);
            gl.colorMask(false, false, false, false);
            gl.depthMask(true);
            gl.depthFunc(gl.LESS);
            drawGround(groundOpacity);
            gl.colorMask(true, true, true, true);
            gl.depthMask(false);
            gl.depthFunc(gl.LEQUAL);
            gl.enable(gl.BLEND);
            gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
            drawGround(groundOpacity);
            gl.depthMask(true);
            gl.depthFunc(gl.LESS);
            gl.disable(gl.POLYGON_OFFSET_FILL);
            gl.disable(gl.STENCIL_TEST);
            gl.stencilMask(0xff);
            drawHalos();
            gl.disableVertexAttribArray(A.n);
            gl.vertexAttrib3f(A.n, 0, 0, 1);
            gl.enable(gl.BLEND);
            gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
        }
        drawHoles();
        drawCrossings();
        gl.depthFunc(gl.LESS);
        // The measured line stays visible through whatever lies in front of it.
        if (measureLine) {
            gl.disable(gl.DEPTH_TEST);
            gl.uniform1i(U.useTex, 0);
            gl.uniform4f(U.col, 0.84, 1.0, 0.35, 1);
            gl.uniform1f(U.alpha, 1.0);
            gl.bindBuffer(gl.ARRAY_BUFFER, measureLine.vb);
            gl.enableVertexAttribArray(A.p);
            gl.vertexAttribPointer(A.p, 3, gl.FLOAT, false, 0, 0);
            gl.drawArrays(gl.LINES, 0, measureLine.count);
            gl.enable(gl.DEPTH_TEST);
        }
        updateStatus();
        updateCompass();
        if (minimap && !minimapHost.hidden)
            minimap.draw(minimapLines(), minimapCamera(view, cssW / cssH));
        transparency.present();
        document.getElementById('transparency-status').textContent = transparency.supported ? '' : say('Opaque surfaces: this device does not support blended transparency.');
        drawLabels();
        linkChanged?.();
    }
    // The view drawn by three.js (SceneThree), made the first time it is drawn, when every layer the
    // page reads is in place. It draws what the page shows: the ground and its image at its opacity
    // (an image drawn from its values with its contours, flat where there is no terrain), the shells,
    // deposit bodies and geological surfaces at theirs (isolation's ghosts among them) with their
    // feature outlines, the sections, sample markers and trenches with the ground cut open over them,
    // the drill holes with their logs, core pXRF tracks and stretches inside the deposit bodies, the
    // outlines, the licence boundary, the frame's lines, the slice and the measured line.
    let three = null;
    function threeEngine() {
        return three ??= SceneThree.create({ canvas, context: threeContext, scene: S, holes, drillStyle, vertices: surfaceVertices, faces: meshFaces,
            drawnFaces: (v, f, cell) => hideSmallPieces && cell ? largePieceFaces(v, f, MIN_PIECE_CELLS * cell ** 3, cell) : f,
            ground: GRID && { nx: GRID.nx, ny: GRID.ny, supported: GRID.supported, nodes: () => groundNodes(GRID) }, flat: SZ, valueDrape,
            lines: { grid: { points: [...groundGrid.points, ...rlPost?.points ?? []], ...FRAME_LINES.grid }, floor: floorGrid && { points: floorGrid.points, ...FRAME_LINES.floor },
                arrows: arrows && { points: arrows.points, ...FRAME_LINES.arrows }, droppers: droppers && { points: droppers.points, ...FRAME_LINES.droppers } }, relief: { colour: GROUND_RELIEF, shadow: GROUND_SHADOW, sun: GROUND_SUN }, groundZ: GZ, groundStep: TSTEP, lift: LIFT, ribbon: RIBBON_M, glow: glowOf,
            stipple: { glsl: STIPPLE_GLSL, px: STIPPLE_PX }, dotted: { glsl: DOTTED_GLSL, px: DOT_PX, spacing: DOT_SPACING_PX }, halo: { px: HALO_PX, alpha: HALO_ALPHA, glsl: haloFadeGlsl(true) },
            rank: { body: i => GROUND_RANK - BODY_RANK[i], beyond: i => 2 * GROUND_RANK - BODY_RANK[i] },
            installed: (i, bounds, source) => { Object.assign(meshes[i], { bounds, geometry: 'ready', outlineSource: source }); }, changed: () => draw(),
            textured: { uvs: record => b64f(record.uv), markerOffsets, markerGlsl: MARKER_GLSL, markerPx: MARKER_PX, stretched: () => sectionStretch },
            trenches: { glsl: TRENCH_CUT_GLSL, rimPx: RIM_PX, cut: trenchCutOf },
            logs: () => ({ meshes: [...drillLogs.meshes, ...drillLogs.trackMeshes], picks: drillLogs.picks }), crossings: crossings.map(x => x.mesh) });
    }
    // The key of the feature whose details are open, which three.js outlines.
    function openFeature() { const open = document.getElementById('feature-inspector'); return open && !open.hidden ? open.dataset.feature ?? null : null; }
    function drawThree() {
        if (contextLost || applyingRestoredState || switchingArea)
            return;
        sceneRevision++;
        if (inspector)
            inspector.changed();
        const engine = threeEngine(), { view, proj, near, far, drill } = viewFrame();
        S.bodies.forEach((_, i) => {
            const ghost = ghostBody(i);
            engine.show(`body:${i}`, !!visible[i]);
            engine.show(`beyond:${i}`, !!visible[i] && showBeyond);
            engine.opacity(`body:${i}`, ghost ? GHOST_ALPHA : bodyOpacity(i));
            engine.show(`edges:${i}`, !!visible[i] && showOutlines && !ghost);
            if (isDeposit(i))
                engine.colour(`body:${i}`, meshes[i].colour);
        });
        geoMeshes.forEach((_, i) => { engine.show(`geology:${i}`, !!geoVisible[i]); engine.opacity(`geology:${i}`, ghostGeology(i) ? GHOST_ALPHA : 1); });
        holes.forEach((_, i) => engine.show(`hole:${i}`, showHoles && holeAreaShown(i)));
        engine.show('logs', showHoles);
        crossings.forEach((x, k) => engine.show(`crossing:${k}`, crossingShown(x)));
        textured.forEach(m => engine.show(`textured:${m.index}`, !!texturedVisible[m.toggle]));
        // An outline layer the ground image's contours draw is left undrawn while that image is shown.
        (S.overlays || []).forEach((ov, oi) => engine.show(`overlay:${oi}`, !!overlayVisible[oi] && !valueDrape.covers(ov, groundOpacity > 0 ? surfaceIndex : -1)));
        // The ground is drawn where the page's own WebGL draws it: under an image the terrain reaches
        // (or lying flat without terrain), else the relief alone where the view has ground images.
        const groundDrawn = groundOpacity > 0 && (surfaceIndex >= 0 ? surfaces[surfaceIndex].count > 0 : !!RELIEF?.count);
        engine.show('boundary', showBoundary);
        engine.show('ground', groundDrawn);
        engine.opacity('ground', groundOpacity);
        engine.show(`ground:${surfaceIndex}`, true);
        engine.show('shade', shadeDrapes);
        engine.show('grid', showGround);
        engine.show('floor', showFloor);
        engine.show('arrows', showArrows);
        parts.forEach((p, i) => engine.show(`dropper:${i}`, !!(showDepths && shown(p, i))));
        engine.clip(clip);
        engine.measure(measurePoints.length === 2 ? measurePoints : null);
        engine.outline(openFeature());
        engine.setCamera({ view, projection: proj, near, far, eye: drill.eye, right: drill.right, pxm: drill.pxm, vexag, distance: camera.distance, width: canvas.clientWidth, height: canvas.clientHeight });
        engine.redraw();
        // The tree's loading marks and the status line under it follow the engine's loads.
        meshes.forEach((m, i) => { m.geometry = engine.state(`body:${i}`); });
        textured.forEach(m => { m.geometry = engine.state(`textured:${m.index}`); });
        layerLoadStatus();
        // The ground images' states, which the status under their list says; an image drawn from its
        // values once ready brings its contours' words and switch to the legend.
        surfaces.forEach((s, i) => { if (!s.count)
            return; const status = engine.state(`ground:${i}`); if (status === s.status)
            return; s.status = status; if (i === surfaceIndex) {
            surfaceTextureStatus();
            if (status === 'ready')
                updateLegend();
        } });
        document.getElementById('transparency-status').textContent = engine.transparency ? '' : say('Opaque surfaces: this device does not support blended transparency.');
        updateStatus();
        updateCompass();
        if (minimap && !minimapHost.hidden)
            minimap.draw(minimapLines(), minimapCamera(view, canvas.clientWidth / canvas.clientHeight));
        drawLabels();
        linkChanged?.();
    }
    // Whether the layer a key names is drawn as a ghost while another is isolated: a ghost is never
    // picked, by a click or under the cursor.
    function ghostKey(key) { return key.startsWith('body:') ? ghostBody(+key.slice(5)) : key.startsWith('beyond:') ? ghostBody(+key.slice(7)) : key.startsWith('geology:') && ghostGeology(+key.slice(8)); }
    // What three.js finds drawn under a point on the screen, among the layers ``accept`` takes; for
    // the cursor, the measure and the camera, everything but the outlines on the ground and ghosts.
    const onSurface = (key) => !key.startsWith('overlay:') && !ghostKey(key);
    function threePick(x, y, accept = onSurface) { return three?.pick(x, y, accept) ?? null; }
    // The point drawn under the pointer, in true metres from the scene's origin.
    function pointAt(x, y) { if (engineName === 'three')
        return threePick(x, y)?.point ?? null; return depthPicker.pick(pickView(), x, y); }
    // A shell's outline, its feature edges made the first time it is drawn outlined.
    function outlineOf(m) {
        if (hideSmallPieces && m.large && m.largeFaces) {
            if (!m.largeOutline)
                m.largeOutline = OUTLINES.build(localPositions(surfaceVertices(m.outlineSource)), m.largeFaces);
            return m.largeOutline;
        }
        if (!m.outline) {
            const source = m.outlineSource;
            m.outline = source ? OUTLINES.build(localPositions(surfaceVertices(source)), meshFaces(source)) : { vb: null, count: 0 };
        }
        return m.outline;
    }
    // Each label's size on the screen by its class and text, measured once in the page's own styles.
    const labelSizes = new Map();
    function measureLabels(host, items) {
        const missing = new Map();
        for (const item of items) {
            const id = `${item.cls}\n${item.text}`;
            if (!labelSizes.has(id))
                missing.set(id, item);
        }
        if (!missing.size)
            return;
        const probes = [...missing].map(([id, item]) => { const probe = document.createElement('div'); probe.className = item.cls; probe.textContent = item.text; probe.style.visibility = 'hidden'; host.append(probe); return [id, probe]; });
        for (const [id, probe] of probes) {
            const box = probe.getBoundingClientRect();
            labelSizes.set(id, [box.width, box.height]);
            probe.remove();
        }
    }
    // The panels over the view, which a label under them would be hidden by: the action bar and the
    // panel open beside it among them.
    const LABEL_OBSTACLES = ['toolbar', 'action-bar', 'dock', 'compass', 'coords', 'slice-panel', 'measure-panel'];
    function labelObstacles() {
        const out = [], host = canvas.getBoundingClientRect();
        for (const id of LABEL_OBSTACLES) {
            const element = document.getElementById(id);
            if (!element || element.hidden || element.style.display === 'none')
                continue;
            const box = element.getBoundingClientRect();
            if (box.width > 0 && box.height > 0)
                out.push({ x0: box.left - host.left, y0: box.top - host.top, x1: box.right - host.left, y1: box.bottom - host.top });
        }
        return out;
    }
    // What an outline's label names on the screen: an area at the middle of its outline, a line at
    // its midpoint, and how far across the screen either is drawn, which its label must fit within.
    function outlineReach(points) {
        let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
        for (const p of points) {
            const q = project(p[0], p[1], GZ(p[0], p[1]));
            if (!q)
                continue;
            x0 = Math.min(x0, q.x);
            y0 = Math.min(y0, q.y);
            x1 = Math.max(x1, q.x);
            y1 = Math.max(y1, q.y);
        }
        return x1 >= x0 ? Math.hypot(x1 - x0, y1 - y0) : 0;
    }
    // The label of a body whose run ranks barren ground first takes its place after the others':
    // its order is offset by more than any area ranks bodies.
    const BARREN_LABEL_ORDER = 100000;
    function drawLabels() {
        const host = document.getElementById('labels');
        const candidates = [];
        const at = (e, n, z) => SceneTools.kept(clip, e - O[0], n - O[1], z - O[2]) ? project(e, n, z) : null;
        const eye = (e, n, z) => { if (!currentMvp)
            return 0; const c = mulVec(currentMvp, [e - O[0], n - O[1], (z - O[2]) * vexag, 1]); return c[3]; };
        // A label of a kind (SceneLabels.RANKS) and class at a point, with its place among its kind.
        function put(kind, cls, text, point, pos, extra = {}) {
            if (!pos || pos.x < -80 || pos.y < -40 || pos.x > viewW + 80 || pos.y > viewH + 40)
                return;
            candidates.push({ text: SceneInspection.value(text), kind, cls, x: pos.x, y: pos.y, width: 0, height: 0, rank: SceneLabels.RANKS[kind] ?? SceneLabels.RANKS.feature, order: 0, depth: point ? eye(...point) : 0, ...extra });
        }
        // The ticks along each edge of the ground grid and up the RL post, every one a candidate; each
        // axis then keeps the round values whose labels clear each other at this distance.
        const ticks = [];
        function axis(items, index, first = 0) {
            const own = [];
            items.forEach((item, k) => { const before = candidates.length; put('tick', item.cls || 'tick', item.text, item.point, project(...item.point), { order: first + k }); if (candidates.length > before) {
                const tick = candidates.pop();
                tick.index = index(item.value, k);
                own.push(tick);
            } });
            ticks.push([own, tick => tick.index]);
        }
        // The RL post stands at the grid's south-west corner, so the grid lines through that corner,
        // or within a quarter of a grid step of it, are left unlabelled there: their labels sat on the
        // post's RL ticks.
        const atPost = (x, y) => !!rlPost && Math.abs(x - GEXT[0]) < STEP / 4 && Math.abs(y - GEXT[1]) < STEP / 4;
        if (showGround) {
            axis(gridE.filter(x => !atPost(x, GEXT[1])).map(x => ({ value: x, text: (localHole ? 'X' : letter('E')) + ' ' + x.toFixed(0), point: [x, GEXT[1], GZ(x, GEXT[1])] })), value => Math.round(value / STEP));
            axis(gridN.filter(y => !atPost(GEXT[0], y)).map(y => ({ value: y, text: (localHole ? 'Y' : letter('N')) + ' ' + y.toFixed(0), point: [GEXT[0], y, GZ(GEXT[0], y)] })), value => Math.round(value / STEP));
            // The post's foot is the floor's corner, so its lowest tick names the floor; the post keeps
            // the ticks counted from the floor up.
            if (rlPost)
                axis(rlTicks.map((z, k) => ({ value: z, text: k === 0 && floorGrid && showFloor ? `${say('Floor')} ${say('RL')} ${z.toFixed(0)}` : `${say('RL')} ${z.toFixed(0)}`, cls: k === 0 && floorGrid && showFloor ? 'tick floor' : 'tick', point: [GEXT[0], GEXT[1], z] })), (_value, k) => k, -rlTicks.length);
            if (localHole) {
                const mx = (GEXT[0] + GEXT[2]) / 2;
                put('area', 'ground', say('Relative origin plane — not observed ground'), null, project(mx, GEXT[3], GZ(mx, GEXT[3])));
            }
        }
        // Without the post the floor is named at its corner under the grid's south-west corner.
        if (floorGrid && showFloor && !(showGround && rlPost))
            put('tick', 'tick floor', `${say('Floor')} ${say('RL')} ${FLOOR_RL.toFixed(0)}`, null, project(GEXT[0], GEXT[1], FLOOR_RL));
        if (showDepths)
            parts.forEach((p, i) => {
                if (!shown(p, i))
                    return;
                const mid = (p.p.top_elevation_m + p.p.ground_elevation_m) / 2;
                put('part', 'depth', `${fmt(p.p.depth_to_top_m)} m`, null, at(p.p.top_easting_m, p.p.top_northing_m, mid), { key: `part:${i}`, order: i });
            });
        // A body a deposit-hypotheses run ranked is named, while shown, above its top by its rank, its
        // leading deposit model's short name and weight and its band of evidence (barren ground's
        // weight and "first" after them where the run ranks barren ground first), in one style
        // whatever its run ranks first (the owner's decisions of 3 and 4 December 2026). The name of a
        // body its run ranks barren ground first takes its place after the others' (the owner's choice
        // of 2 December 2026), so in a crowd the names of the bodies their runs rank a deposit model
        // first keep their places; its full name is the label's hover and heads its details. Every
        // body is named when the page opens, and a name that finds no clear place is written over the
        // labels there, though never under a panel (SceneLabels.place, ``always``), except the name of
        // a body its run ranks barren ground first that does not glow, which there gives way: on the
        // licence's opening view some sixty names otherwise pile up over one another, none readable.
        // Closer in, where there is room, it is written; the pointer resting on the body names it. Its
        // dot is its leading deposit model's colour, whatever the body is filled in.
        meshes.forEach((m, i) => {
            const deposit = S.bodies[i].deposit;
            if (!deposit || !visible[i] || ghostBody(i) || !m.bounds)
                return;
            const b = m.bounds, top = [(b[0] + b[3]) / 2, (b[1] + b[4]) / 2, b[5] + 10];
            put('deposit', 'deposit', SceneInspection.depositLabel(deposit), top, at(...top), { key: `body:${i}`, title: SceneInspection.shellName(S.bodies[i]), order: (barrenFirst(i) ? BARREN_LABEL_ORDER : 0) + deposit.rank, beside: true, always: !(barrenFirst(i) && !(glowOf(i) > 0)), swatch: `rgb(${(modelColour(i) ?? m.colour).map(v => Math.round(v * 255)).join(',')})` });
        });
        // A best-ranked proposed hole is named before the other designs collared beside it, which
        // stand beside it or give way, and the designs by their rank.
        if (showHoles)
            holes.forEach((o, i) => {
                if (!(o.path && holeAreaShown(i) && (o.kind !== 'historical' || labelHistorical)))
                    return;
                const best = !!o.h.proposal?.best, point = [o.h.e, o.h.n, o.z + 6];
                put(o.kind === 'proposed' ? (best ? 'best' : 'proposed') : 'hole', o.kind === 'proposed' ? (best ? 'hole proposed best' : 'hole proposed') : 'hole', o.h.label || o.h.id, point, at(...point), { key: `hole:${i}`, order: o.h.proposal?.rank ?? i, beside: o.kind === 'proposed' });
            });
        if (showHoles && drillView)
            drillLogs.trackLabels(drillView, O).forEach((label, k) => put('track', 'track', label.text, label.at, at(...label.at), { dy: -0.9, order: k }));
        measurePoints.forEach((q, i) => put('measure', 'measure', i ? 'B' : 'A', null, project(q[0] + O[0], q[1] + O[1], q[2] + O[2])));
        if (measurePoints.length === 2) {
            const a = measurePoints[0], b = measurePoints[1], r = SceneTools.measure(a, b);
            put('measure', 'measure', `${fmt(r.slope, 1)} m`, null, project((a[0] + b[0]) / 2 + O[0], (a[1] + b[1]) / 2 + O[1], (a[2] + b[2]) / 2 + O[2]));
        }
        // A dug trench shown is named at its start, where its chainage begins.
        textured.forEach(m => { const trench = S.textured[m.index].trench; if (!trench || !texturedVisible[m.toggle])
            return; const point = [trench.start[0], trench.start[1], trench.start[2] + LIFT]; put('line', 'line', trench.id, point, at(...point), { key: `trench:${m.index}`, beside: true }); });
        // An outline that carries a label is named on the ground: an area in the middle of its outline,
        // a line or any other feature at its midpoint, the line or feature only once it is drawn wide
        // enough on the screen to carry its name (SceneLabels.bySize), so far off the outlines go
        // unnamed and their names come in as the camera nears them. A trench, historical or proposed,
        // is named as a dug trench is: at its first point, where its chainage begins, however small it
        // is drawn, by its id as recorded.
        (S.overlays || []).forEach((ov, oi) => {
            if (!overlayVisible[oi])
                return;
            (overlayRings[oi] || []).forEach((r, ri) => {
                if (!r.label || !r.pts.length)
                    return;
                const role = labelRole(ov, r);
                if (role === 'trench') {
                    const [x, y] = r.pts[0], point = [x, y, GZ(x, y) + LIFT];
                    put('line', 'line', r.label, point, at(...point), { key: `overlay:${oi}:${ri}`, beside: true });
                    return;
                }
                let x = 0, y = 0;
                if (role === 'area') {
                    const xs = r.pts.map(p => p[0]), ys = r.pts.map(p => p[1]);
                    x = (Math.min(...xs) + Math.max(...xs)) / 2;
                    y = (Math.min(...ys) + Math.max(...ys)) / 2;
                }
                else {
                    [x, y] = r.pts[Math.floor(r.pts.length / 2)];
                }
                const point = [x, y, GZ(x, y) + LIFT];
                put(role, role, say(r.label), point, at(...point), { key: `overlay:${oi}:${ri}`, order: oi, ...(role === 'area' ? { beside: true } : { opacity: outlineReach(r.pts) }) });
            });
        });
        const axisTicks = ticks.flatMap(([own]) => own);
        measureLabels(host, [...candidates, ...axisTicks]);
        for (const item of [...candidates, ...axisTicks]) {
            const size = labelSizes.get(`${item.cls}\n${item.text}`);
            item.width = size[0];
            item.height = size[1];
            // The reach measured above becomes the label's opacity, from how wide it is.
            if (item.opacity !== undefined)
                item.opacity = SceneLabels.bySize(item.opacity, item.width);
            // Nearer labels of one kind take their places first.
            if (!['deposit', 'tick', 'proposed', 'best'].includes(item.kind))
                item.order = item.depth;
        }
        const kept = [];
        for (const [own, index] of ticks) {
            const step = SceneLabels.thin(own, index);
            kept.push(...own.filter(tick => index(tick) % step === 0));
        }
        const placed = SceneLabels.place([...candidates.filter(item => item.opacity === undefined || item.opacity > 0), ...kept], viewW, viewH, labelObstacles());
        const safe = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
        host.innerHTML = placed.map(item => {
            const [x, y] = SceneLabels.at(item), style = [`left:${x.toFixed(1)}px`, `top:${y.toFixed(1)}px`];
            if (item.opacity !== undefined && item.opacity < 1)
                style.push(`opacity:${item.opacity.toFixed(2)}`);
            if (item.swatch)
                style.push(`--swatch:${item.swatch}`);
            return `<div class="${item.cls}"${item.key ? ` data-inspect="${safe(item.key)}"` : ''}${item.title ? ` title="${safe(item.title)}"` : ''} style="${style.join(';')}">${safe(item.text)}</div>`;
        }).join('');
    }
    // What an outline's label names, which decides its place among the labels: an area of the view,
    // an observed line, a trench, or any other feature. The view records it on the layer
    // (``label_role``); a view written before it did names its areas by the areas it declares.
    function labelRole(ov, ring) {
        if (ov.label_role === 'area' || ov.label_role === 'line' || ov.label_role === 'trench' || ov.label_role === 'feature')
            return ov.label_role;
        return (S.focus_areas || []).some(a => a.name === ring.label) ? 'area' : 'feature';
    }
    // The wheel zooms about the drawn point under the cursor; the picker gives true metres, the
    // camera works in displayed ones, so its height takes the vertical exaggeration.
    SceneCamera.install(camera, canvas, document.getElementById('labels'), draw, (x, y) => { if (!currentMvp || contextLost)
        return null; const p = pointAt(x, y); return p && [p[0], p[1], p[2] * vexag]; });
    // Which proposed hole tests which part, so a surface and a row can say so.
    const targets = holes.filter(o => o.kind === 'proposed' && o.h.body);
    const targetsByBody = {};
    const targetsByPart = {};
    targets.forEach(o => {
        (targetsByBody[o.h.body] = targetsByBody[o.h.body] || []).push(o.h.id);
        targetsByPart[o.h.body + '#' + o.h.part] = o.h.id;
    });
    function vol(v) { return v == null || !isFinite(v) ? '-' : Math.round(v).toLocaleString('en-US'); }
    // A base within one base cell of the extraction floor was cut by it rather than by geology.
    function onFloor(v) { return FLOOR_M > 0 && v != null && isFinite(v) && v >= FLOOR_M - 30; }
    function escapeHTML(value) { return String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
    const hud = document.getElementById('hud');
    const panel = document.getElementById('panel');
    // A slider is drawn as Blueprint draws one, its track filled in the pressed blue up to the
    // handle. Firefox draws that fill itself (::-moz-range-progress); Chrome and Safari have no part
    // for it, so the style fills the track up to the share --fill, which the page keeps on each
    // slider as it is built and moved.
    function fillRange(input) {
        const min = input.min === '' ? 0 : +input.min, max = input.max === '' ? 100 : +input.max, share = max > min ? (+input.value - min) / (max - min) : 0;
        input.style.setProperty('--fill', String(Math.max(0, Math.min(1, share))));
    }
    function fillRanges(root) { root.querySelectorAll('input[type=range]').forEach(fillRange); }
    // Where the browser lets a page draw a list's choices (the style's appearance: base-select), a
    // list shows its choice through a button holding <selectedcontent>, the one part the style can
    // cut short, so a long choice ends in an ellipsis before the list's arrows rather than running
    // under them. Elsewhere the browser shows the list as its own and needs no button.
    function menuLists(root) {
        if (typeof CSS === 'undefined' || !CSS.supports('appearance', 'base-select'))
            return;
        root.querySelectorAll('select').forEach(select => { if (select.querySelector(':scope>button'))
            return; const button = document.createElement('button'); button.className = 'choice'; button.append(document.createElement('selectedcontent')); select.prepend(button); });
    }
    document.addEventListener('input', e => { if (e.target instanceof HTMLInputElement && e.target.type === 'range')
        fillRange(e.target); }, true);
    // Shells grouped by the inversion they came from; the heading names its area and survey. The
    // bodies a deposit-hypotheses run ranked are listed apart, under Deposit hypotheses.
    const blockInfo = {};
    (S.blocks || []).forEach(b => { blockInfo[b.scope] = b; });
    const byScope = {};
    S.bodies.forEach((bd, i) => { if (certaintyOf[i] >= 0 || bd.deposit)
        return; const k = bd.scope || ''; (byScope[k] = byScope[k] || []).push(i); });
    const shellName = SceneInspection.shellName;
    // Where an inversion is headed: its area, or licence-wide where it covers every area.
    function scopeWhere(record) { return record.scope_area ? say(record.scope_area) : record.licence_wide ? say('Licence-wide') : ''; }
    // An inversion as a row under its level names it: by its survey and its lines, and by its area
    // only where the row stands outside that area's group.
    function inversionTitle(record, area) {
        const where = area !== null && layerArea(record) === area ? '' : scopeWhere(record);
        const words = [where, record.scope_method && say(record.scope_method)].filter(Boolean).join(' — ') + ('scope_lines' in record && record.scope_lines ? ` (${record.scope_lines})` : '');
        return words || (record.scope && byScope[record.scope] ? scopeTitle(record.scope) : String(record.scope || '').replace(/_/g, ' '));
    }
    // The bands of a deposit body's evidence, strongest first, as the tree heads them; a page
    // written before 30 November 2026 records barren ground ranked first as a band of its own.
    const DEPOSIT_BANDS = [['very strong', 'Very strong evidence'], ['strong', 'Strong evidence'], ['positive', 'Positive evidence'], ['weak', 'Weak evidence'], ['barren', 'Barren ground ranked first']];
    function depositBand(deposit) { return deposit.glow ?? deposit.evidence ?? ''; }
    function scopeTitle(scope, bd = S.bodies[byScope[scope][0]]) { if (bd.scope_area || bd.licence_wide || bd.scope_method)
        return [scopeWhere(bd), bd.scope_method && say(bd.scope_method)].filter(Boolean).join(' — ') + (bd.scope_lines ? ` (${bd.scope_lines})` : ''); const info = blockInfo[scope]; return info ? say(info.title) : scope.replace(/_/g, ' '); }
    // The view records each layer's category. A layer that records none is placed by what it holds:
    // a hung section is an IP line's, a shell goes with the survey its quantity was inverted from.
    const MAGNETIC_QUANTITIES = new Set(['susceptibility', 'mvi_amplitude']);
    function categoryOf(record, kind) {
        if (record.category)
            return record.category;
        if (kind === 'textured')
            return String(record.group || '').startsWith('Surface samples') ? 'geochemistry' : 'ip';
        if (kind === 'body') {
            const quantity = String(record.quantity || '').toLowerCase();
            return MAGNETIC_QUANTITIES.has(quantity) ? 'magnetics' : quantity === 'coincidence' ? 'coincidence' : 'ip';
        }
        return 'context';
    }
    // Geophysics lists each method under a heading of its own: the magnetic models, maps and sections
    // under Magnetics, the IP lines' sections, the joint 3-D IP models and any IP map under IP. The
    // volumes a magnetic and a chargeable body both hold belong to neither alone, so they have their own.
    const GEOPHYSICS = [['magnetics', 'Magnetics'], ['ip', 'IP'], ['coincidence', 'Magnetic and chargeable coincidence']];
    // A group's limits are stated only where its members share one stretch; a line or population on
    // its own stretch says so instead of quoting the first member's numbers for all.
    // A section on its shells' fixed scale (``legend.scale``) draws that scale's bar, unless the
    // shells' card above already draws it; while the reader asks for each section's own stretch, its
    // ``stretch_legend`` is its legend.
    const texturedLegend = (i) => (sectionStretch ? S.textured[i].stretch_legend : undefined) || S.textured[i].legend || {};
    function legendHTML(members, barsDrawn = new Set()) {
        const legends = members.map(texturedLegend), legend = legends[0];
        if (!legend)
            return '';
        const colours = (legend.colours || []).filter(c => /^#[0-9a-f]{6}$/i.test(c));
        let out = '';
        if (legend.scale && SHELL_SCALES[legend.scale]) {
            out += barsDrawn.has(legend.scale) ? `<div><small>${escapeHTML(say('On the same scale as the shells above.'))}</small></div>` : scaleBar(legend.scale, [], -1);
            if (legend.note)
                out += `<div><small>${escapeHTML(say(legend.note))}</small></div>`;
            return out;
        }
        if (legend.classes) {
            const trench = S.textured[members[0]].trench;
            out += legend.classes.filter(c => /^#[0-9a-f]{6}$/i.test(c.colour)).map(c => `<div><span class="sw" style="background:${c.colour}"></span>${escapeHTML(say(c.label))}</div>`).join('');
            if (trench && !trench.proposed)
                out += `<div><small>${escapeHTML(say('Depth'))}: ${escapeHTML(SceneInspection.trenchDimension(trench.depth))}; ${escapeHTML(say('Width'))}: ${escapeHTML(SceneInspection.trenchDimension(trench.width))}</small></div>`;
            return out;
        }
        if (colours.length > 1)
            out += `<div class="ramp" style="background:linear-gradient(to right,${colours.join(',')})"></div>`;
        const shared = legends.every(l => l.minimum === legend.minimum && l.maximum === legend.maximum);
        const limits = shared && legend.minimum != null ? format('{0} to {1} {2}', Number(legend.minimum).toLocaleString('en', { maximumFractionDigits: 3 }), Number(legend.maximum).toLocaleString('en', { maximumFractionDigits: 3 }), say(legend.units || '')) : say('low to high, each on its own stretch');
        out += `<div class="range">${escapeHTML(limits)} · ${escapeHTML(say(legend.normalization || 'linear'))} · ${escapeHTML(legend.palette || '')}</div>`;
        if (legend.note)
            out += `<div><small>${escapeHTML(say(legend.note))}</small></div>`;
        return out;
    }
    // The fixed scales the shells, and the sections drawn on them, are coloured on
    // (color_ramps.SHELL_SCALES): each scale's colours, limits and decade ticks as the pipeline wrote
    // them, and the quantity its bar is headed by.
    const SHELL_SCALES = S.shell_scales || {};
    const SCALE_TITLES = { susceptibility: 'Magnetic susceptibility', chargeability: 'Chargeability', resistivity: 'Resistivity' };
    // A level on a bar, in its scale's unit: three significant figures, and whole numbers from 100.
    const scaleNumber = (value) => value >= 100 ? String(Math.round(value)) : String(Number(value.toPrecision(3)));
    // How near (a share of the bar's length) two level labels over a bar may stand before the later
    // is left a bare tick: about one label's width at the legend's width.
    const LEVEL_LABEL_GAP = 0.12;
    /** The bar of the scale ``name``: its colours evenly from its minimum to its maximum, a tick under
        it at each decade with its value, a tick over it at the level of each shell of ``shells`` with
        that level's value, and a marker at the level of the shell ``marked`` (whose details are open;
        -1 for none). A label that would crowd a nearer one is left out, its tick kept; the marked
        level's label is always written. */
    function scaleBar(name, shells, marked) {
        const scale = SHELL_SCALES[name];
        if (!scale)
            return '';
        const at = (position) => { const p = Math.min(Math.max(position, 0), 1); return `left:${(100 * p).toFixed(2)}%`; };
        const edge = (position) => position < 0.06 ? ' start' : position > 0.94 ? ' end' : '';
        const levels = new Map();
        shells.forEach(i => { const bd = S.bodies[i]; if (Number.isFinite(bd.scale_position) && Number.isFinite(bd.scale_value))
            levels.set(bd.scale_position, bd.scale_value); });
        const markedAt = marked >= 0 && S.bodies[marked]?.scale === name && Number.isFinite(S.bodies[marked].scale_position) ? S.bodies[marked].scale_position : null;
        if (markedAt !== null && !levels.has(markedAt))
            levels.set(markedAt, S.bodies[marked].scale_value);
        const labelled = markedAt === null ? [] : [markedAt];
        [...levels.keys()].sort((a, b) => a - b).forEach(p => { if (labelled.every(q => Math.abs(p - q) >= LEVEL_LABEL_GAP))
            labelled.push(p); });
        const ticks = [...levels].sort((a, b) => a[0] - b[0]).map(([p, value]) => `<span class="level${p === markedAt ? ' marked' : ''}${edge(p)}" style="${at(p)}">${labelled.includes(p) ? `<span>${escapeHTML(scaleNumber(value))}</span>` : ''}</span>`).join('');
        const decades = scale.decades.map(d => `<span class="${edge(d.position).trim()}" style="${at(d.position)}">${escapeHTML(d.text)}</span>`).join('');
        const words = `${format('{0} to {1} {2}', scaleNumber(scale.minimum), scaleNumber(scale.maximum), say(scale.unit))} · ${say('log')} · ${say(scale.palette)}`;
        return `<div class="scale-bar" data-scale="${escapeHTML(name)}" role="img" aria-label="${escapeHTML(words)}">`
            + (levels.size ? `<div class="scale-levels">${ticks}</div>` : '')
            + `<div class="ramp" style="background:linear-gradient(to right,${scale.colours.filter(c => /^#[0-9a-f]{6}$/i.test(c)).join(',')})">${markedAt !== null ? `<span class="scale-marker" style="${at(markedAt)}"></span>` : ''}</div>`
            + `<div class="scale-decades">${decades}</div><div class="range">${escapeHTML(words)}</div></div>`;
    }
    const texturedByCategory = {};
    Object.keys(texturedToggles).forEach(t => { const c = categoryOf(S.textured[texturedToggles[t][0]], 'textured'); (texturedByCategory[c] = texturedByCategory[c] || []).push(t); });
    // The sub-areas the layers are listed under, in the order the view declares its places to go
    // to, then any other area a layer names. A view whose layers name no area lists them flat.
    const AREAS = (() => {
        const named = new Set([...S.bodies, ...(S.textured || []), ...(S.overlays || []), ...(S.surfaces || []), ...(S.drillholes || [])].map(layerArea).filter(Boolean));
        return [...(S.focus_areas || []).map(a => a.name).filter(name => named.delete(name)), ...named];
    })();
    const DRAPE_GROUPS = { base: 'Base map', remote_sensing: 'Remote sensing' };
    // A ground image list's images, ordered and headed by area as the tree is, the licence-wide ones
    // last under Licence-wide where the view has areas, and within an area by group (a magnetic
    // run's survey), each heading once, so an image's name need not repeat its area or group.
    function drapeOptions(list) {
        let out = '', current = null, opened = false;
        const rank = (i) => { const area = layerArea(S.surfaces[i]); return area ? AREAS.indexOf(area) : AREAS.length; };
        const groupOf = (i) => { const sd = S.surfaces[i]; return sd.group || DRAPE_GROUPS[sd.category] || ''; }, keyOf = (i) => layerArea(S.surfaces[i]) + '\n' + groupOf(i);
        const members = S.surfaces.map((_, i) => i).filter(i => drapeList(i) === list), first = new Map();
        members.forEach(i => { if (!first.has(keyOf(i)))
            first.set(keyOf(i), i); });
        members.sort((a, b) => rank(a) - rank(b) || first.get(keyOf(a)) - first.get(keyOf(b)) || a - b).forEach(i => {
            const sd = S.surfaces[i], area = layerArea(sd), key = keyOf(i);
            const heading = [area || (AREAS.length ? 'Licence-wide' : ''), groupOf(i)].filter(Boolean).map(say).join(' · ');
            if (key !== current) {
                if (opened)
                    out += '</optgroup>';
                opened = !!heading;
                if (opened)
                    out += `<optgroup label="${escapeHTML(heading)}">`;
                current = key;
            }
            out += `<option value="${i}">${escapeHTML(say(sd.name))}</option>`;
        });
        if (opened)
            out += '</optgroup>';
        return out;
    }
    // A list's choice and the ground opacity, outside the list's area groups. One ground image shows
    // at a time, so every list shows it where it holds it and None where another list does.
    function groundImages(list) {
        if (!(S.surfaces || []).some((_, i) => drapeList(i) === list))
            return '';
        const suffix = listSuffix(list);
        return `<div class="row"><label>${escapeHTML(say('Ground image'))} <select id="drape${suffix}" data-drape="${list}">${drapeOptions(list)}<option value="-1">${escapeHTML(say('None'))}</option></select></label></div><div id="surface-status${suffix}" class="grpnote" role="status"></div>${valueDrape.controls(list)}`
            + `<div class="row"><label>${escapeHTML(say('Ground opacity'))} <input id="alp${suffix}" data-alpha type="range" min="0" max="1" step="0.05" value="${groundOpacity}"></label></div>`;
    }
    function syncDrapeLists() {
        const list = surfaceIndex >= 0 ? drapeList(surfaceIndex) : null;
        hud.querySelectorAll('select[data-drape]').forEach(select => { select.value = select.dataset.drape === list ? String(surfaceIndex) : '-1'; });
        valueDrape.sync();
    }
    // A category's rows, all of them (area null) or those of one area ('' the licence-wide ones).
    function inArea(record, area) { return area === null || layerArea(record) === area; }
    function overlayRows(category, area = null) { return (S.overlays || []).map((ov, oi) => [ov, oi]).filter(([ov]) => categoryOf(ov, 'overlay') === category && inArea(ov, area)).map(([ov, oi]) => `<div class="row"><label><input type="checkbox" data-ov="${oi}" ${overlayVisible[oi] ? 'checked' : ''}> ${escapeHTML(say(ov.name || ov.title))}</label>${rowActions(`ov:${oi}`)}</div><div id="overlay-status-${oi}" class="grpnote" role="status"></div>`).join(''); }
    // Each trench a row of its own: its tick and a button to its details, the proposed trenches,
    // the dug trenches and the historical ones each under their heading.
    function trenchKind(m) { const trench = S.textured[m.index].trench; return trench.proposed ? 'proposed' : trench.historical ? 'historical' : 'dug'; }
    // A deposit-body trench is named with its tier, and its class where a hole-value run gave one,
    // as a deposit-body hole is, so it is never read as a target trench.
    function trenchTags(p) {
        if (p?.ground_kind !== 'deposit body')
            return '';
        const tier = ` <small>${escapeHTML(say(SceneInspection.TIER_TAGS['deposit body']))}</small>`;
        return p.trench_class ? `${tier} <small>${escapeHTML(say(SceneInspection.TRENCH_CLASSES[p.trench_class] ?? p.trench_class))}</small>` : tier;
    }
    function trenchRows(area) {
        const own = textured.filter(m => isTrench(m) && (area === null || m.area === area));
        const row = (m) => `<div class="row"><label><input type="checkbox" data-tx="${escapeHTML(m.toggle)}" aria-label="${escapeHTML(m.name)}" ${texturedVisible[m.toggle] ? 'checked' : ''}></label> <button type="button" data-inspect="trench:${m.index}">${escapeHTML(m.name)}</button>${trenchTags(S.textured[m.index].trench.proposed)}</div>`;
        return [['Proposed trenches', 'proposed'], ['Dug trenches', 'dug'], ['Historical trenches', 'historical']].map(([heading, kind]) => {
            const members = own.filter(m => trenchKind(m) === kind);
            return members.length ? `<div class="grp">${escapeHTML(say(heading))}</div>` + members.map(row).join('') : '';
        }).join('');
    }
    function texturedRows(category, area = null) { return (texturedByCategory[category] || []).filter(t => area === null || textured[texturedToggles[t][0]].area === area).map(t => `<div class="row"><label><input type="checkbox" data-tx="${escapeHTML(t)}" ${texturedVisible[t] ? 'checked' : ''}> ${escapeHTML(say(textured[texturedToggles[t][0]].group))} (${texturedToggles[t].length})</label>${rowActions(`tx:${t}`)}</div>`).join(''); }
    // Every group, sub-group and list of further thresholds opens closed (the owner's request of 23
    // November 2026); one the reader opens or closes stays so while the page is in use, through a
    // change of language that rebuilds the tree.
    const groupOpen = {};
    // The layer ticks a group switches, the same found in a group's markup, and the selector that
    // finds a tick again once the tree is rebuilt.
    const LAYER_TICKS = 'input[data-i],input[data-g],input[data-ov],input[data-tx],input[data-holes],input[data-proposed],input#bnd';
    const HOLDS_LAYER = /<input[^>]*(?:data-(?:i|g|ov|tx|holes|proposed)="|id="bnd")/;
    // A group of the layer tree, drawn as a node of Blueprint's tree (the owner's decision of 4
    // December 2026): a heading that folds, with the tick that switches its layers and how many of
    // them are shown, "3 of 12", after its name (syncGroups). A group holding no layer tick (only
    // notes, such as a model with no shell at any declared level, or controls that are not layers)
    // has no tick of its own, since it would switch nothing. The count is drawn from the heading's
    // data-count, so the heading's own text stays its name.
    function group(id, title, content, kind = '') {
        if (!content)
            return '';
        const name = escapeHTML(say(title));
        const tick = HOLDS_LAYER.test(content) ? `<input type="checkbox" data-group-switch aria-label="${name}">` : '';
        return `<details class="layer-group${kind ? ' ' + kind : ''}" id="${id}"${groupOpen[id] ? ' open' : ''}><summary>${tick}<span class="title">${name}</span></summary>${content}</details>`;
    }
    // Inside a category, one collapsible group per area that has layers there, then the licence-wide
    // group.
    function areaGroups(category, rows) {
        if (!AREAS.length)
            return rows(null);
        return [...AREAS, ''].map((area, k) => group(`${category}-area-${k}`, area || 'Licence-wide', rows(area), 'area-group')).join('');
    }
    // How an area is named in an id of the tree: every area, one of the view's, or licence-wide.
    function areaKey(area) { return area === null ? 'all' : area === '' ? 'licence' : `a${AREAS.indexOf(area)}`; }
    function tickSelector(control) { return control.id ? '#' + control.id : ['i', 'g', 'ov', 'tx', 'holes', 'proposed'].filter(key => control.dataset[key] != null).map(key => `input[data-${key}="${control.dataset[key]}"]`)[0]; }
    // A group's tick is on where every layer in it is shown, off where none is, and shows a dash
    // where some are (Blueprint's indeterminate checkbox). Pressing it while any of its layers is
    // shown hides them and remembers which they were; pressing it while none is shows those again,
    // or, when it remembers none, all of them but one level of each quantity of an inversion, its
    // leading level where the group lists it, since an inversion shows one level of a quantity at a
    // time. Ticking a layer yourself forgets what the groups holding it remembered.
    const areaMemory = {};
    function oneLevelEach(ticks) {
        const taken = new Set(), lead = (t) => t.dataset.i != null && !!S.bodies[+t.dataset.i].leading;
        return [...ticks.filter(lead), ...ticks.filter(t => !lead(t))].filter(t => { const key = t.dataset.i != null ? levelKey[+t.dataset.i] : ''; if (!key)
            return true; if (taken.has(key))
            return false; taken.add(key); return true; });
    }
    function groupLayers(details) { return Array.from(details.querySelectorAll(LAYER_TICKS)); }
    function switchGroup(details) {
        const ticks = groupLayers(details), shown = ticks.filter(t => t.checked);
        let chosen = shown, on = false;
        if (shown.length)
            areaMemory[details.id] = shown.map(tickSelector);
        else {
            const remembered = ticks.filter(t => (areaMemory[details.id] || []).includes(tickSelector(t)));
            delete areaMemory[details.id];
            chosen = remembered.length ? remembered : oneLevelEach(ticks);
            on = true;
        }
        // Each layer is switched through its own tick, as a click would, and the view drawn once.
        switchingArea = true;
        for (const t of chosen) {
            t.checked = on;
            t.dispatchEvent(new Event('change'));
        }
        switchingArea = false;
        syncGroups();
        updateLegend();
        draw();
    }
    function syncGroups() {
        hud.querySelectorAll('details.layer-group').forEach(details => {
            const summary = details.querySelector(':scope>summary');
            if (!summary)
                return;
            const ticks = groupLayers(details), shown = ticks.filter(t => t.checked).length, tick = summary.querySelector(':scope>input[data-group-switch]');
            if (ticks.length)
                summary.dataset.count = format('{0} of {1}', shown, ticks.length);
            else
                delete summary.dataset.count;
            if (tick) {
                tick.checked = shown > 0 && shown === ticks.length;
                tick.indeterminate = shown > 0 && shown < ticks.length;
            }
        });
    }
    let groupsStale = false;
    function syncGroupsSoon() { if (groupsStale)
        return; groupsStale = true; queueMicrotask(() => { groupsStale = false; syncGroups(); }); }
    // The tree hears every change of a tick in it, in the capture phase, so it hears the change
    // events the page sends a tick, which do not bubble: a group's tick switches its group, and a
    // layer's tick, once the change is done, updates every group's tick and count and, ticked
    // by the reader, makes the groups holding it forget what they remembered.
    hud.addEventListener('change', event => {
        const target = event.target;
        if (!(target instanceof HTMLInputElement))
            return;
        if (target.matches('input[data-group-switch]')) {
            const details = target.closest('details');
            if (details)
                switchGroup(details);
            return;
        }
        if (!target.matches(LAYER_TICKS))
            return;
        if (!switchingArea)
            for (let details = target.closest('details'); details; details = details.parentElement?.closest('details') ?? null)
                delete areaMemory[details.id];
        syncGroupsSoon();
    }, true);
    // The arrow keys move through the tree as through Blueprint's: down and up to the next and the
    // last heading or control shown, right to open a group or into it, left to fold a group or out to
    // the group holding it. A list or a slider keeps its own arrows.
    function treeItems() { return Array.from(hud.querySelectorAll('summary,input,button,select')).filter(item => item.getClientRects().length > 0); }
    hud.addEventListener('keydown', event => {
        if (event.altKey || event.ctrlKey || event.metaKey || !event.key.startsWith('Arrow'))
            return;
        const at = event.target;
        if (at.matches('select,input[type=range],input[type=search],input[type=text]'))
            return;
        const items = treeItems(), k = items.indexOf(at), summary = at.closest('summary'), details = at.closest('details');
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            const next = k < 0 ? null : items[k + (event.key === 'ArrowDown' ? 1 : -1)];
            if (next) {
                next.focus();
                event.preventDefault();
            }
            return;
        }
        if (event.key === 'ArrowRight' && summary && details) {
            if (!details.open)
                details.open = true;
            else
                items.find(item => details.contains(item) && !summary.contains(item))?.focus();
            event.preventDefault();
        }
        if (event.key === 'ArrowLeft' && details) {
            if (summary && details.open)
                details.open = false;
            else
                (summary ? details.parentElement?.closest('details') : details)?.querySelector(':scope>summary')?.focus();
            event.preventDefault();
        }
    });
    // The notes and qualifications live behind the About button, word for word in the page's language.
    function qualifications() {
        let html = '';
        const note = (text) => `<div class="grpnote">${escapeHTML(text)}</div>`;
        for (const text of S.scene_notes || [])
            html += `<div class="grpnote" data-scene-note>${escapeHTML(say(text))}</div>`;
        if (localHole)
            html += `<div class="grpnote"><b>${escapeHTML(say('LOCAL metres; no licence or model alignment.'))}</b> ${escapeHTML(S.coordinate_basis)}<br>${escapeHTML(say('Point pXRF observations are not interval grades; logged lengths are not true widths. Path and display extent are assumptions or recorded log coverage, not an end-of-hole declaration.'))}</div>`;
        if (TER && TER.display_fallback)
            html += note(format('Terrain support: {0}/{1} cells within source coverage; {2} nearest-value display fills; {3} unsupported cells omitted. Display terrain is not planning evidence.', TER.observed_valid.filter(Boolean).length, TER.nx * TER.ny, (TER.derived_interpolated || []).filter(Boolean).length, TER.display_fallback.filter(Boolean).length));
        if (S.surfaces && S.surfaces.length)
            html += note(TER ? format('Terrain: {0}–{1} m elevation', TER.min.toFixed(0), TER.max.toFixed(0)) : format('Surface elevation: {0} m', SZ.toFixed(0)));
        if (!localHole)
            html += note(say("The status bar names what is drawn nearest the eye under the pointer. Of a ground image of data that carries its cells' values (a satellite index) it gives the value of the cell holding the point, to within half the step the values are stored in; of a surface drawn between its cells' centres (a magnetic grid, a zonation surface, a deposit map) the value drawn at the point, interpolated between the four centres around it as it is coloured, then in brackets the value of the cell holding it; of a class image the class its colour keys; of a shell its quantity and level. A picture, a colour composite, a section and a sample layer carry only their colours on the page, so the bar names them as an image."));
        html += note(say("The page's address records the view (the camera, the vertical exaggeration, the language, the panel open, the ground image and the layers shown), so a copy of it, or Copy link, opens the same view on another reader's page; it follows the view as it changes without adding to the browser's history."));
        Object.keys(byScope).forEach(scope => { const info = blockInfo[scope]; if (info)
            html += `<div class="grpnote"><b>${escapeHTML(say(info.title))}</b><br>${escapeHTML(say(info.facts))}</div>`; });
        (S.blocks || []).filter(b => !byScope[b.scope]).forEach(b => { html += `<div class="grpnote"><b>${escapeHTML(say(b.title))}</b><br>${escapeHTML(say(b.facts))} ${escapeHTML(say(b.note || 'Too few lines to invert on their own, so this block has no bodies.'))}</div>`; });
        if (S.bodies.length)
            html += note(say('Shells show alternative thresholds of each model, one level of each quantity at a time. Flat caps can mark the terrain or model limits.'));
        const judgedBases = [...new Set(S.bodies.filter(b => b.inside_doi_basis).map(b => say(b.inside_doi_basis)))];
        if (judgedBases.length)
            html += note(format("Each shell is drawn as the solid its model makes at the shell's level inside the depth of investigation ({0}, the levels the holes are judged at), closed where the resolved ground ends, ground outside the run's footprint counted as unresolved; no part of a shell beyond it is drawn as a body, since the data do not constrain that ground, and a shell that lies wholly beyond it says so in its list. The share inside is the share of its volume. Each shell's details keep its run's qualification. {1}", judgedBases.join('; '), floorNote()));
        const beyondBases = [...new Set(S.bodies.filter(b => b.beyond_doi_basis).map(b => b.beyond_doi_basis))];
        if (beyondBases.length)
            html += note(format("Show the magnetic models below their depth of investigation, under Geophysics and off when the page opens, draws each magnetic shell's part beyond its model's depth of investigation ({0}), where the model still holds the shell's level: solid in the shell's colour, as everything is, with darker dots, so it is told apart from the plain solid above it, which it meets where the solid is cut. Together they are the shell its run contoured, within the same ground, core depth, footprint and sensitivity floor. It is not a body: the readings constrain that ground too weakly to draw one there, and it is drawn so that a magnetic high over it is not taken for one the inversion missed.", beyondBases.join('; ')));
        if (targets.length) {
            html += `<div class="grp">${escapeHTML(format('Where this survey says to test ({0})', targets.length))}</div>`;
            targets.forEach(o => {
                const idx = parts.findIndex(p => (S.bodies[p.body].stem || '') === o.h.body && p.p.part === o.h.part);
                const q = idx >= 0 ? parts[idx].p : null, into = q ? format('into {0}: top {1} m below ground, {2} m3', `${shellName(S.bodies[parts[idx].body])} #${q.part}`, fmt(q.depth_to_top_m), vol(q.volume_m3)) : '';
                html += `<div class="grpnote"><b>${escapeHTML(o.h.id)}</b>${o.h.depth_m ? ` ${escapeHTML(format('{0} m planned', fmt(o.h.depth_m)))}` : ''}${into ? `, ${escapeHTML(into)}` : ''}.</div>`;
            });
        }
        if (geoMeshes.length)
            html += note(say('Geological model unit surfaces (GemPy), drawn solid.'));
        if (parts.length)
            html += note(format("The table's geometric axis bearing describes the extracted surface, not a measured geological strike. Depth-to-top droppers are drawn for the largest {0} parts, or for the part picked in the table, which lists every part's depth.", LABELLED));
        if (arrows)
            html += note(format("Magnetisation direction (MVI): a {0} m cyan arrow from each part centroid along the part's mean magnetisation; a body magnetised by induction alone points along the Earth's field, remanent magnetisation may point along or across that field.", ARROW_M));
        return html + displayNotes(note);
    }
    // What the page does to show the data that changes no value: each note says so.
    function displayNotes(note) {
        let html = '';
        if (S.bodies.length || (S.geology || []).length)
            html += note(say("Presentation only: bodies, shells and geological surfaces are lit by a key light from the viewer's upper right, a lighter sky above and a darker ground below, added in linear colour with a soft roll-off toward white; a face lit head-on shows its legend colour, within 1.4 CIEDE2000. Draped images, sections, samples and holes are drawn unlit in their legends' colours."));
        if (!localHole)
            html += note(say("Presentation only: the overview map, a panel the bar along the left edge opens, shows the licence, its areas and IP lines in plan, north up, at one scale east and north, with the camera, the ground it sees and the point it looks at; a click on it moves that point there."));
        if (S.bodies.length || (S.geology || []).length)
            html += note(say("Presentation only: Isolate, in a shell's or a geological surface's details or by right-clicking or long-pressing a shell, draws every other shell and surface as a faint ghost, each surface at 12 % opacity (a closed shell seen through both its sides about 23 %), which cannot be picked; drapes, sections, holes and labels stay as they are. Show all or Esc ends it."));
        if (S.bodies.some(bd => bd.display_cell_m))
            html += note(format("Presentation only: with Hide pieces smaller than {0} model cells on, every separate piece of a shell whose volume is less than {0} of its model's display cells (an open piece, cut by the ground or the model's edge, measured by its bounding box) is left out of the view, so a licence-wide view shows the bodies rather than flecks of single cells. The shell's details, volumes and records keep every piece. It is on when the page opens.", MIN_PIECE_CELLS));
        if (S.bodies.length)
            html += note(format("Presentation only: with Outline the bodies on, each body's silhouette and its edges sharper than {0}° are drawn as thin dark lines. They are off when the page opens, since on the many small shells of a licence-wide view they darken the shells' colours.", SceneShading.CREASE_DEGREES));
        html += note(say("Presentation only: the labels give way to one another so that none covers another: the areas' names first, then the deposit bodies', the lines' and every other feature's, the coordinates last, each moved beside what it names where its own place is taken, and left out where there is no room until the camera gives it some. Every deposit body's name is always written: where no clear place is left it is written over the labels there, but not under a panel, where it could not be read. The name of a body whose run ranks barren ground first takes its place after the others'. A line's or a feature's name shows once it is drawn wide enough on the screen to carry it. A deposit body's label gives its rank, its leading deposit model's short name, that model's weight as a percentage and its band of evidence, and, where its run ranks barren ground first, barren ground first with barren ground's weight after them; the full name is on the label's hover and in the body's details."));
        if (TER && (S.surfaces || []).length)
            html += note(format("Presentation only: the ground is the terrain over its whole extent: where the ground image has no pixel, beyond its extent or where it is clear, and all over when the image list says None, the terrain is drawn in grey, lit from the north-west as a hillshade is, and the image lies over it in its own colours. The ground opacity fades the whole ground, the image and the grey relief alike: at 100 % the ground is opaque where nothing else is drawn on the same line of sight, lower down it is drawn see-through at that opacity, and at 0 it is not drawn at all, so whatever lies beneath it shows whole. Over the shells, sections, surfaces and holes beneath or above it the ground is drawn at {0} % of the ground opacity, so they show through it even at 100 %.", Math.round(100 * groundOverSolids)));
        if (textured.some(m => m.marker))
            html += note(format("Presentation only: far off, the sample markers grow about their ground points until the smallest is {0} pixels across, those above a population's fence growing as much and staying the larger, so that a licence-wide view shows every sample; close up each is drawn at its own size.", MARKER_PX));
        if (textured.some(m => !isTrench(m)))
            html += note(say("Presentation only: far off, a section's picture is drawn from levels each the average of the one above (a class picture's by its commonest class), as the ground images are, so that a licence-wide view does not show one cell in many for each pixel of the screen; close up every cell is drawn whole."));
        if (S.bodies.length || (S.textured || []).length || (S.geology || []).length)
            html += note(say("Presentation only: the corners of the shells, sections and sample markers are stored in steps of at most 5 cm within each one's box, so none is drawn more than 2.5 cm from where it was computed; the models' cells and the runs' records stay the data."));
        return html;
    }
    // The layer tree, rebuilt from the view's state whenever the language changes.
    function buildHud() {
        hud.querySelectorAll('details.layer-group').forEach(d => { groupOpen[d.id] = d.open; });
        loadMarks = '';
        const filtering = document.activeElement?.id === 'layer-filter';
        // The tree is written in the other language too, so the filter finds a layer by either name.
        const other = SceneI18n.during(SceneI18n.language === 'mn' ? 'en' : 'mn', treeHtml);
        // The filter heads the tree and the loading note stands at its foot, held at the panel's bottom
        // edge while the tree scrolls, so its coming and going moves no row of the tree.
        hud.innerHTML = filterBox() + treeHtml() + `<div id="layer-filter-empty" class="non-ideal" role="status" data-filter-keep hidden><scene-icon name="search"></scene-icon><b>${escapeHTML(say('No layer matches'))}</b><span>${escapeHTML(say('Try another name, in English or in Mongolian.'))}</span></div>`
            + '<div id="layer-status" class="grpnote" role="status" data-filter-keep></div>';
        nameInOtherLanguage(other);
        wireHud();
        wireFilter(filtering);
    }
    // The layer tree's rows and groups, in the page's language, from the view's state.
    function treeHtml() {
        let html = '';
        // The holes the drill calculations designed head the tree: each area's with a switch, each hole
        // by its id, rank and class, a click away from its details.
        const proposedRows = (area) => {
            const own = holes.map((o, i) => ({ o, i })).filter(({ o }) => o.kind === 'proposed' && (area === null || layerArea(o.h) === area));
            if (!own.length)
                return '';
            const key = area ?? layerArea(own[0].o.h);
            return `<div class="row"><label><input type="checkbox" data-proposed="${escapeHTML(key)}" ${proposedAreaOn[key] !== false ? 'checked' : ''}> ${escapeHTML(say('Proposed holes'))} (${own.length})</label></div>`
                + own.map(({ o, i }) => { const p = o.h.proposal; return `<div class="row proposed-hole">${proposedSwatch()}<button type="button" data-inspect="hole:${i}">${escapeHTML(o.h.id)}</button> #${p?.rank ?? ''} <small>${escapeHTML(say(PROPOSED_CLASSES[proposedKey(p)]))}</small>${p?.tier && p.tier !== 'target' ? ` <small>${escapeHTML(say(SceneInspection.TIER_TAGS[p.tier]))}</small>` : ''}</div>`; }).join('');
        };
        if (holes.some(o => o.kind === 'proposed'))
            html += group('layers-proposed', 'Proposed drill holes', areaGroups('layers-proposed', proposedRows));
        // The bodies a deposit-hypotheses run ranked follow, by the band of their evidence, strongest
        // first, then by area, each area's in their rank order (the owner's decision of 4 December
        // 2026), every one a tick of its own, every one shown when the page opens
        // (scene_deposits.OPENING_RULE). Each is marked by a dot in its leading deposit model's colour,
        // as its label is, beside its name, which names that model; the kind of body after it names
        // what its fill says.
        const depositRows = (band) => (area) => {
            const own = S.bodies.map((bd, i) => ({ bd, i })).filter(({ bd }) => bd.deposit && depositBand(bd.deposit) === band && inArea(bd, area));
            return own.sort((a, b) => a.bd.deposit.rank - b.bd.deposit.rank || a.i - b.i).map(({ bd, i }) => {
                const model = modelColour(i), c = (model ?? bd.colour).map(v => Math.round(v * 255));
                return `<div class="layer-row"><label class="shell"><input type="checkbox" data-i="${i}" ${visible[i] ? 'checked' : ''}><span class="sw${model ? ' dot' : ''}" style="background:rgb(${c.join(',')})"></span>${escapeHTML(shellName(bd))} <small>${escapeHTML(SceneInspection.depositSource(bd.deposit))}</small></label>${rowActions(`body:${i}`)}</div>`;
            }).join('');
        };
        if (S.bodies.some(bd => bd.deposit)) {
            const recorded = new Set(S.bodies.flatMap(bd => bd.deposit ? [depositBand(bd.deposit)] : []));
            const bands = [...DEPOSIT_BANDS, ...[...recorded].filter(band => !DEPOSIT_BANDS.some(([known]) => known === band)).map((band) => [band, band || 'Unknown'])];
            html += group('layers-deposits', 'Deposit hypotheses', bands.map(([band, title], k) => group(`layers-deposits-band-${k}`, title, areaGroups(`layers-deposits-band-${k}`, depositRows(band)), 'band-group')).join(''));
        }
        const nhist = holes.filter(o => o.kind === 'historical').length;
        let drilling = localHole ? `<div class="grpnote"><b>${escapeHTML(say('LOCAL metres · no geospatial alignment'))}</b></div>` : '';
        drilling += '<div id="drill-log-controls"></div>';
        const holeCount = (own) => { const recorded = own.filter(o => o.kind !== 'proposed').length, proposed = own.length - recorded; return `${escapeHTML(say('Drill holes'))}: ${recorded} ${escapeHTML(say('recorded'))}${proposed ? ` / ${proposed} ${escapeHTML(say('proposed'))}` : ''}`; };
        if (holeBuf && !AREAS.length)
            drilling += `<div class="row"><label><input id="hol" type="checkbox" ${showHoles ? 'checked' : ''}> ${holeCount(holes.filter(o => o.kind !== 'proposed'))}</label></div>`;
        if (nhist && holeBuf)
            drilling += `<div class="row"><label><input id="hlab" type="checkbox" ${labelHistorical ? 'checked' : ''}> ${escapeHTML(say('Label historical holes'))}</label></div>`;
        drilling += areaGroups('layers-drilling', area => {
            const own = area === null || !holeBuf ? [] : holes.filter(o => layerArea(o.h) === area && o.kind !== 'proposed');
            return (area !== null && own.length ? `<div class="row"><label><input type="checkbox" data-holes="${escapeHTML(area)}" ${holeAreaOn[area] ? 'checked' : ''}> ${holeCount(own)}</label></div>` : '') + overlayRows('drilling', area) + trenchRows(area);
        });
        if (drillLogData.unlocated_hole_indices.length)
            drilling += `<div class="grpnote">${escapeHTML(say('No display trajectory: collar or trajectory coordinates are incomplete. Inspect source records:'))} ${drillLogData.unlocated_hole_indices.map(i => `<button type="button" data-inspect="hole:${i}">${escapeHTML(S.drillholes[i].id)}</button>`).join(' ')}</div>`;
        html += group('layers-drilling', 'Drilling', drilling);
        let geo = '';
        // Each inversion lists every level of each of its quantities, one of them shown at a time. A
        // shell under its level's group is named by its inversion, with its level after it where the
        // group's name does not give it.
        const shellRow = (i, named = shellName(S.bodies[i]), level = '') => {
            const bd = S.bodies[i];
            const c = bd.colour.map(v => Math.round(v * 255));
            const tested = targetsByBody[bd.stem || ''], inside = bd.inside_doi_fraction;
            const facts = level ? [escapeHTML(level)] : [];
            if (inside != null && isFinite(inside))
                facts.push(inside > 0 ? `${(100 * inside).toFixed(0)}% ${escapeHTML(say('within the depth of investigation'))}` : escapeHTML(say(bd.beyond_doi_basis ? 'wholly beyond the depth of investigation; drawn only dotted' : 'wholly beyond the depth of investigation; not drawn')));
            else {
                if (bd.depth_to_top_m != null && isFinite(bd.depth_to_top_m))
                    facts.push(escapeHTML(format('top {0} m below ground', bd.depth_to_top_m.toFixed(0))));
                if (bd.doi_constrained_fraction != null && isFinite(bd.doi_constrained_fraction))
                    facts.push(escapeHTML(format(bd.doi_basis === 'sensitivity' ? 'within sensitivity DOI {0}%' : 'within DOI {0}%', (100 * bd.doi_constrained_fraction).toFixed(0))));
            }
            if (tested)
                facts.push(escapeHTML(tested.join(', ')));
            return `<div class="layer-row"><label class="shell"><input type="checkbox" data-i="${i}" ${isOn(i) ? 'checked' : ''}><span class="sw" style="background:${swatchBackground(c, !!meshes[i].stripes)}"></span>${escapeHTML(named)}${facts.length ? ` <small>${facts.join(' · ')}</small>` : ''}</label>${rowActions(`body:${i}`)}</div>`;
        };
        // A method's shells in an area, by level (the owner's decision of 4 December 2026): each level
        // a group of its own holding every inversion's shell at it, so ticking a level's group shows the
        // area at that level, each shell named by its inversion, and a declared level an inversion has
        // no shell at said under the level, in the shell's place. Two inversions that would read alike
        // under one level are told apart by their runs. Coincidences, one volume to a pair of models,
        // are listed as they are.
        const models = (method, area) => {
            const own = Object.values(byScope).flat().filter(i => categoryOf(S.bodies[i], 'body') === method && inArea(S.bodies[i], area));
            const absent = (S.absent_shells || []).filter(a => categoryOf(a, 'body') === method && inArea(a, area));
            if (!own.length && !absent.length)
                return '';
            const heading = `<div class="grp">${escapeHTML(say('3-D models'))}</div>`;
            if (method === 'coincidence')
                return heading + own.map(i => shellRow(i)).join('');
            const levels = new Map();
            const into = (record, row, shell = record) => { const [key, title] = SceneInspection.levelGroup(shell); const level = levels.get(key) || { title, members: [] }; level.members.push({ record, row }); levels.set(key, level); };
            own.forEach(i => { const bd = S.bodies[i]; into(bd, named => shellRow(i, named, SceneInspection.levelGroup(bd)[1] === shellName(bd) ? '' : shellName(bd))); });
            absent.forEach(a => into(a, named => `<div class="grpnote">${escapeHTML(format('{0}: no shell at this level', named))}</div>`, { quantity: a.quantity, level_kind: 'absolute', level: a.level, unit: a.unit }));
            return heading + [...levels.values()].map(({ title, members }, k) => {
                const named = members.map(({ record }) => inversionTitle(record, area));
                const rows = members.map(({ record, row }, m) => row(named.filter(name => name === named[m]).length > 1 && record.run_id ? `${named[m]} · ${record.run_id}` : named[m])).join('');
                return group(`layers-${method}-${areaKey(area)}-level-${k}`, title, rows, 'level-group');
            }).join('');
        };
        let switches = '';
        if (levelKey.some((key, i) => key && levelSiblings(i).length))
            switches += `<div class="grpnote">${escapeHTML(say('One level of each quantity of a model is shown at a time: ticking a level hides the others.'))}</div>`;
        if (parts.length)
            switches += `<div class="row"><button type="button" id="parts-table" aria-pressed="${tableOn}">${escapeHTML(say('Table of shell parts'))}</button></div>`;
        // How certain the bodies are and the magnetic models below their depth of investigation are
        // groups of their own under Geophysics (the owner's decision of 4 December 2026).
        const certainty = certaintyOf.some(shell => shell >= 0) ? `<div class="row"><select id="certainty" aria-label="${escapeHTML(say('How certain each body is'))}">${Object.keys(EXTENTS).map(key => `<option value="${key}"${key === shellExtent ? ' selected' : ''}>${escapeHTML(say(EXTENTS[key]))}</option>`).join('')}</select></div>` : '';
        const beyond = S.bodies.some(bd => bd.beyond_doi_basis) ? `<div class="row"><label><input id="beyond-doi" type="checkbox" ${showBeyond ? 'checked' : ''}> ${escapeHTML(say('Show the magnetic models below their depth of investigation (dotted)'))}</label></div>` : '';
        const sections = (method, area) => { const rows = texturedRows(method, area); return rows && `<div class="grp">${escapeHTML(say('Sections'))}</div>${rows}`; };
        for (const [method, title] of GEOPHYSICS)
            geo += group(`layers-${method}`, title, groundImages(method) + areaGroups(`layers-${method}`, area => models(method, area) + sections(method, area) + overlayRows(method, area)), 'method-group');
        geo += group('layers-certainty', 'How certain each body is', certainty) + group('layers-beyond', 'Below the depth of investigation', beyond);
        if (switches)
            geo += `<div id="model-layer-controls">${switches}</div>`;
        html += group('layers-geophysics', 'Geophysics', geo);
        if (geoMeshes.length)
            html += group('layers-geology', 'Geology layers', areaGroups('layers-geology', area => area ? '' : geoMeshes.map((m, i) => { const c = m.colour.map(v => Math.round(v * 255)); return `<div class="layer-row"><label class="row"><input type="checkbox" data-g="${i}" ${geoVisible[i] ? 'checked' : ''}><span class="sw" style="background:rgb(${c[0]},${c[1]},${c[2]})"></span>${escapeHTML(m.name)}</label>${rowActions(`geology:${i}`)}</div>`; }).join('')));
        html += group('layers-geochemistry', 'Geochemistry', areaGroups('layers-geochemistry', area => texturedRows('geochemistry', area) + texturedRows('other', area)));
        html += group('layers-maps', 'Maps and remote sensing', groundImages('') + areaGroups('layers-maps', area => MAP_OUTLINES.map(category => overlayRows(category, area)).join('')));
        const boundary = (S.boundary || []).length && !localHole ? `<div class="row"><label><input id="bnd" type="checkbox" ${showBoundary ? 'checked' : ''}> ${escapeHTML(say('Licence boundary'))}</label></div>` : '';
        const context = areaGroups('layers-context', area => (area ? '' : boundary) + overlayRows('context', area));
        html += group('layers-context', 'Areas and lines', context);
        let display = `<div class="row"><label>${escapeHTML(say('Vertical exaggeration'))} <input id="vex" type="range" min="1" max="4" step="0.1" value="${vexag}"></label></div>`;
        display += `<div class="row"><label>${escapeHTML(say('Shell opacity'))} <input id="body-alpha" type="range" min="0.05" max="1" step="0.05" value="${bodyAlpha}"></label></div>`;
        if (S.surfaces && S.surfaces.length)
            display += `<div class="row"><label><input id="shd" type="checkbox" ${shadeDrapes ? 'checked' : ''}> ${escapeHTML(say('Shade drapes by terrain'))}</label></div>`;
        if (S.bodies.some(bd => bd.display_cell_m))
            display += `<div class="row"><label><input id="pieces" type="checkbox" ${hideSmallPieces ? 'checked' : ''}> ${escapeHTML(format('Hide pieces smaller than {0} model cells', MIN_PIECE_CELLS))}</label></div>`;
        if (S.bodies.length)
            display += `<div class="row"><label><input id="outl" type="checkbox" ${showOutlines ? 'checked' : ''}> ${escapeHTML(say('Outline the bodies'))}</label></div>`;
        if (S.bodies.some((_, i) => modelColour(i)))
            display += `<div class="row"><label title="${escapeHTML(say("Off: each deposit-hypothesis body is filled in the colour of the quantity it was found in, and its leading deposit model's colour is the dot on its label."))}"><input id="by-model" type="checkbox" ${colourByModel ? 'checked' : ''}> ${escapeHTML(say('Colour bodies by deposit model'))}</label></div>`;
        display += `<div class="row"><label><input id="grd" type="checkbox" ${showGround ? 'checked' : ''}> ${escapeHTML(say(localHole ? 'Relative origin grid (not ground)' : 'Ground grid and coordinates'))}</label></div>`;
        if (floorGrid)
            display += `<div class="row"><label title="${escapeHTML(floorNote())}"><input id="flr" type="checkbox" ${showFloor ? 'checked' : ''}> ${escapeHTML(say('Floor'))}: ${escapeHTML(say('RL'))} ${FLOOR_RL.toFixed(0)}</label></div>`;
        display += `<div class="row"><label><input id="dep" type="checkbox" ${showDepths ? 'checked' : ''}> ${escapeHTML(say('Depth-to-top droppers'))}</label></div>`;
        if (arrows)
            display += `<div class="row"><label><input id="arw" type="checkbox" ${showArrows ? 'checked' : ''}><span class="sw" style="background:rgb(26,242,255)"></span> ${escapeHTML(say('MVI directions'))}</label></div>`;
        display += '<div id="transparency-status" class="grpnote" role="status"></div>';
        html += group('layers-display', 'Display', display);
        return html;
    }
    // The tree's controls wired to the view, once the tree is written.
    function wireHud() {
        const on = (id, type, handler) => { const element = document.getElementById(id); if (element)
            element.addEventListener(type, handler); };
        const toggleOf = (id, set) => on(id, 'change', e => { set(e.target.checked); updateLegend(); draw(); });
        on('vex', 'input', e => { vexag = parseFloat(e.target.value); draw(); });
        on('body-alpha', 'input', e => { bodyAlpha = parseFloat(e.target.value); draw(); });
        toggleOf('shd', v => { shadeDrapes = v; });
        toggleOf('outl', v => { showOutlines = v; });
        toggleOf('by-model', v => { colourByModel = v; recolourDeposits(); });
        toggleOf('pieces', v => { hideSmallPieces = v; syncPieces(); if (inspector)
            inspector.refresh(); });
        toggleOf('grd', v => { showGround = v; });
        toggleOf('flr', v => { showFloor = v; });
        toggleOf('dep', v => { showDepths = v; });
        toggleOf('beyond-doi', v => { showBeyond = v; });
        on('certainty', 'change', e => { const chosen = e.target.value; if (chosen in EXTENTS)
            shellExtent = chosen; syncCertainty(); updateLegend(); if (tableOn)
            renderPartsTable(); draw(); });
        toggleOf('arw', v => { showArrows = v; });
        toggleOf('hol', v => { showHoles = v; });
        toggleOf('hlab', v => { labelHistorical = v; });
        toggleOf('bnd', v => { showBoundary = v; });
        on('parts-table', 'click', () => { tableOn = !tableOn; document.getElementById('parts-table').setAttribute('aria-pressed', String(tableOn)); renderPartsTable(); if (tableOn)
            panels.show('details'); });
        hud.querySelectorAll('input[data-ov]').forEach(cb => cb.addEventListener('change', e => { const oi = +e.target.dataset.ov; overlayVisible[oi] = e.target.checked; if (overlayVisible[oi])
            ensureOverlay(oi);
        else
            releaseOverlay(oi); updateLegend(); draw(); }));
        hud.querySelectorAll('input[data-g]').forEach(cb => cb.addEventListener('change', e => { geoVisible[parseInt(e.target.dataset.g, 10)] = e.target.checked; updateLegend(); draw(); }));
        hud.querySelectorAll('input[data-tx]').forEach(cb => cb.addEventListener('change', e => { texturedVisible[e.target.dataset.tx] = e.target.checked; updateLegend(); draw(); }));
        hud.querySelectorAll('input[data-proposed]').forEach(cb => cb.addEventListener('change', e => { proposedAreaOn[e.target.dataset.proposed] = e.target.checked; rebuildHoles(); updateLegend(); draw(); }));
        hud.querySelectorAll('input[data-holes]').forEach(cb => cb.addEventListener('change', e => { holeAreaOn[e.target.dataset.holes] = e.target.checked; rebuildHoles(); updateLegend(); draw(); }));
        // Showing a level of a quantity hides its other levels in the same inversion (levelKey).
        hud.querySelectorAll('input[data-i]').forEach(cb => cb.addEventListener('change', e => {
            const tick = e.target, i = +tick.dataset.i;
            setShown(i, tick.checked);
            if (tick.checked)
                for (const j of levelSiblings(i)) {
                    setShown(j, false);
                    const other = hud.querySelector(`input[data-i="${j}"]`);
                    if (other)
                        other.checked = false;
                }
            updateLegend();
            if (tableOn)
                renderPartsTable();
            draw();
        }));
        // None hides the image shown only from the list holding it, so the lists, restored one after
        // another once the graphics context is back, leave shown an image another list holds.
        hud.querySelectorAll('select[data-drape]').forEach(select => select.addEventListener('change', () => {
            const index = parseInt(select.value, 10);
            if (index < 0 && (surfaceIndex < 0 || drapeList(surfaceIndex) !== select.dataset.drape))
                return;
            if (index === surfaceIndex && surfaces[index]?.status === 'error')
                releaseSurfaceTexture(index);
            surfaceIndex = index;
            syncDrapeLists();
            updateLegend();
            draw();
        }));
        hud.querySelectorAll('input[data-alpha]').forEach(input => input.addEventListener('input', () => {
            groundOpacity = parseFloat(input.value);
            hud.querySelectorAll('input[data-alpha]').forEach(other => { if (other !== input) {
                other.value = input.value;
                fillRange(other);
            } });
            draw();
        }));
        syncDrapeLists();
        valueDrape.wire(hud);
        (S.overlays || []).forEach((_, oi) => overlayLoadStatus(oi));
        drillLogs.controls(document.getElementById('drill-log-controls'), () => { if (inspector)
            inspector.setIntervals(drillLogs.picks); updateLegend(); draw(); });
        hud.querySelectorAll('button[data-row-action]').forEach(button => button.addEventListener('click', () => rowAction(button)));
        hud.querySelectorAll('input[data-layer-alpha]').forEach(input => input.addEventListener('input', () => { layerAlpha[+input.dataset.layerAlpha] = parseFloat(input.value); draw(); }));
        SceneToolbar.relabel(hud);
        syncGroups();
        layerLoadStatus();
        fillRanges(hud);
        menuLists(hud);
    }
    // A layer's actions in its row of the tree, shown while the pointer is on the row or the keyboard
    // in it, as Blueprint's minimal icon buttons (the owner's decision of 4 December 2026): frame
    // the layer in the view; for a shell or a geological surface isolate it (Isolate as its details
    // give it), show its details and, for a shell, set its own opacity on a slider beneath the row.
    // A deposit body and a coincidence have no opacity of their own (a deposit body is solid where
    // it glows and see-through where it does not, a coincidence solid). The
    // actions are faded out rather than hidden while the row is not in use, since a hidden button
    // cannot take the keyboard's focus and Tab would pass them by; they stay while one is pressed
    // (a layer isolated, a slider open), and on a screen without a pointer that hovers. They lie
    // over the end of the row rather than beside it (the page's CSS), so a row's name keeps the
    // panel's width: deep in the tree, the Mongolian names especially, beside them it wrapped to
    // half a dozen lines.
    function rowActions(key) {
        const [kind, first] = key.split(':'), i = +first, body = kind === 'body', shell = body && !isDeposit(i) && !isCoincidence(i);
        const buttons = [['frame', 'zoom-to-fit', 'Zoom to the layer', '']];
        if (body || kind === 'geology')
            buttons.push(['isolate', 'eye-open', 'Isolate', ` aria-pressed="${isolated && isolated.kind === (body ? 'body' : 'geology') && isolated.index === (body ? ownerOf(i) : i)}"`]);
        if (shell)
            buttons.push(['opacity', 'tint', 'Opacity', ` aria-expanded="false" aria-controls="layer-alpha-${i}"`]);
        if (body || kind === 'geology')
            buttons.push(['details', 'info-sign', 'Show details', '']);
        const slider = shell ? `<label class="layer-alpha" id="layer-alpha-${i}" hidden>${escapeHTML(say('Opacity'))} <input type="range" min="0.05" max="1" step="0.05" value="${layerAlpha[i] ?? 1}" data-layer-alpha="${i}"></label>` : '';
        return `<span class="row-actions">${buttons.map(([action, icon, tip, state]) => `<button type="button" class="icon" data-row-action="${action}" data-feature="${escapeHTML(key)}" data-tip="${tip}"${state}><scene-icon name="${icon}"></scene-icon></button>`).join('')}</span>${slider}`;
    }
    // Where a layer of the tree lies: a shell's or a surface's box, the extents of a group of
    // sections or trenches, or the rings of an outline layer.
    function layerPoints(key) {
        const [kind, ...rest] = key.split(':'), index = +rest[0];
        if (kind === 'geology') {
            const m = geoMeshes[index];
            if (!m)
                return null;
            const b = m.bounds ??= SceneInspection.vertexBounds(surfaceVertices(S.geology[index]));
            return b ? [[b[0], b[1], b[2]], [b[3], b[4], b[5]]] : null;
        }
        if (kind === 'tx') {
            const points = (texturedToggles[rest.join(':')] || []).flatMap(k => featurePoints(`${isTrench(textured[k]) ? 'trench' : 'section'}:${textured[k].index}`) || []);
            return points.length ? points : null;
        }
        if (kind === 'ov') {
            const rings = overlayRings[index] || (Array.isArray(S.overlays[index].rings) ? S.overlays[index].rings : []);
            const points = rings.flatMap((_, r) => featurePoints(`overlay:${index}:${r}`) || []);
            return points.length ? points : null;
        }
        return featurePoints(key);
    }
    function rowAction(button) {
        const key = button.dataset.feature || '', [kind, first] = key.split(':'), i = +first;
        if (button.dataset.rowAction === 'frame') {
            let tries = 0;
            const frame = () => { const points = layerPoints(key); if (points && points.length)
                frameFeature(points);
            else if (tries++ < 100)
                setTimeout(frame, 50); };
            frame();
        }
        if (button.dataset.rowAction === 'isolate') {
            const target = { kind: kind === 'body' ? 'body' : 'geology', index: kind === 'body' ? ownerOf(i) : i };
            if (isolated && isolated.kind === target.kind && isolated.index === target.index)
                showAll();
            else
                isolate(target.kind, i);
        }
        if (button.dataset.rowAction === 'opacity') {
            const slider = document.getElementById(`layer-alpha-${i}`);
            if (slider) {
                slider.hidden = !slider.hidden;
                button.setAttribute('aria-expanded', String(!slider.hidden));
                if (!slider.hidden)
                    slider.querySelector('input')?.focus();
            }
        }
        if (button.dataset.rowAction === 'details' && inspector) {
            panels.show('details');
            inspector.inspect(key);
        }
    }
    // The filter at the head of the layer tree (the owner's decision of 4 December 2026): it keeps
    // the rows whose name holds what is typed, in English or in Mongolian, with the groups holding
    // them, which it opens, and every row of a group whose own name holds it; while it finds
    // nothing it says so, in the manner of Blueprint's non-ideal state. Cleared, it closes the
    // groups it opened, and the tree is as it was. It keeps what is typed through a change of
    // language, which rebuilds the tree.
    let layerFilter = '';
    let filterOpened = null;
    const FILTER_ROWS = '.layer-row,label.shell,.row,.proposed-hole,label.row';
    function filterBox() {
        const label = escapeHTML(say('Filter layers'));
        return `<div class="tree-filter" data-filter-keep><scene-icon name="search"></scene-icon><input id="layer-filter" type="search" autocomplete="off" spellcheck="false" placeholder="${label}" aria-label="${label}" aria-controls="hud" value="${escapeHTML(layerFilter)}"></div>`;
    }
    // Each heading and row of the tree carries its name in the other language (data-other), read
    // from the tree written in it, which holds the same rows in the same order.
    function nameInOtherLanguage(other) {
        const holder = document.createElement('template');
        holder.innerHTML = other;
        const named = `summary,${FILTER_ROWS}`, here = hud.querySelectorAll(named), there = holder.content.querySelectorAll(named);
        if (here.length !== there.length)
            return;
        here.forEach((element, k) => { element.dataset.other = there[k].textContent || ''; });
    }
    function wireFilter(focused) {
        const input = document.getElementById('layer-filter');
        input.addEventListener('input', () => { layerFilter = input.value; applyFilter(); });
        input.addEventListener('keydown', event => { if (event.key === 'Escape' && input.value) {
            input.value = '';
            layerFilter = '';
            applyFilter();
            event.stopPropagation();
        } });
        applyFilter();
        if (focused)
            input.focus();
    }
    function applyFilter() {
        const query = layerFilter.trim().toLocaleLowerCase(), empty = document.getElementById('layer-filter-empty');
        hud.querySelectorAll('.filtered-out').forEach(element => element.classList.remove('filtered-out'));
        if (!query) {
            if (filterOpened)
                for (const [id, open] of Object.entries(filterOpened)) {
                    const details = document.getElementById(id);
                    if (details instanceof HTMLDetailsElement)
                        details.open = open;
                }
            filterOpened = null;
            if (empty)
                empty.hidden = true;
            return;
        }
        if (!filterOpened) {
            const opened = {};
            hud.querySelectorAll('details.layer-group').forEach(details => { opened[details.id] = details.open; });
            filterOpened = opened;
        }
        const holds = (element) => !!element && `${element.textContent}\n${element.dataset.other || ''}`.toLocaleLowerCase().includes(query);
        let found = 0;
        // Whether anything in a group (or a wrapper of rows) is kept; a group whose name holds what is
        // typed keeps all it holds.
        const visit = (container, whole) => {
            let kept = false;
            for (const child of Array.from(container.children)) {
                if (child.tagName === 'SUMMARY' || child.hasAttribute('data-filter-keep'))
                    continue;
                let keep = whole;
                if (child instanceof HTMLDetailsElement && child.classList.contains('layer-group')) {
                    const named = !whole && holds(child.querySelector(':scope>summary'));
                    keep = visit(child, whole || named) || named || whole;
                    if (named)
                        found++;
                    if (keep && !whole)
                        child.open = true;
                }
                else if (child.matches(FILTER_ROWS)) {
                    if (!whole && holds(child)) {
                        keep = true;
                        found++;
                    }
                }
                else if (child.querySelector(`${FILTER_ROWS},details.layer-group`))
                    keep = visit(child, whole) || whole;
                child.classList.toggle('filtered-out', !keep);
                kept ||= keep;
            }
            return kept;
        };
        visit(hud, false);
        if (empty)
            empty.hidden = found > 0;
    }
    function updateSurfaceLegend(index = surfaceIndex) {
        const panel = document.getElementById('surface-legend');
        if (!panel)
            return;
        panel.replaceChildren();
        // The heights the ground spans, which a label floating over the scene used to state.
        if (TER) {
            const range = document.createElement('div');
            range.className = 'terrain-range';
            range.textContent = format('Terrain: {0}–{1} m elevation', TER.min.toFixed(0), TER.max.toFixed(0));
            panel.append(range);
        }
        const legend = S.surfaces?.[index]?.legend;
        if (!legend)
            return;
        if (legend.kind === 'classes') {
            (legend.classes || []).forEach(c => { if (!/^#[0-9a-f]{6}$/i.test(c.colour || ''))
                return; const row = document.createElement('div'), swatch = document.createElement('span'); swatch.className = 'sw'; swatch.style.background = c.colour; swatch.style.opacity = String(c.opacity ?? 1); row.append(swatch, document.createTextNode(say(c.label || ''))); panel.append(row); });
            if (legend.version) {
                const policy = document.createElement('div');
                policy.textContent = format('Classes (colour standard {0})', legend.version);
                panel.append(policy);
            }
            if (legend.note) {
                const note = document.createElement('div');
                note.textContent = say(legend.note);
                panel.append(note);
            }
            return;
        }
        const colours = (legend.colours || []).filter(c => /^#[0-9a-f]{6}$/i.test(c));
        if (colours.length > 1) {
            const bar = document.createElement('div');
            bar.className = 'ramp';
            bar.style.background = 'linear-gradient(to right,' + colours.join(',') + ')';
            panel.append(bar);
        }
        const values = document.createElement('div');
        values.textContent = legend.kind === 'rgb' ? format('RGB source bands {0} | separate display stretches', legend.bands.join(', ')) : `${format('{0} to {1} {2}', Number(legend.minimum).toLocaleString('en', { maximumFractionDigits: 2 }), Number(legend.maximum).toLocaleString('en', { maximumFractionDigits: 2 }), say(legend.units || legend.unit || ''))} · ${format('{0} scale', say(legend.normalization || 'linear'))}${legend.center === 0 ? ` · ${say('centre 0')}` : ''}`;
        values.className = 'range';
        panel.append(values);
        if (legend.palette) {
            const policy = document.createElement('div');
            policy.textContent = legend.version ? format('Palette: {0} (colour standard {1})', legend.palette, legend.version) : format('Palette: {0}', legend.palette);
            panel.append(policy);
        }
        valueDrape.legend(panel, index);
        const surface = S.surfaces[index];
        if (legend.note || surface.scientific_metadata || surface.qualification || surface.dataset_manifest) {
            const details = document.createElement('details'), summary = document.createElement('summary');
            summary.textContent = say('Source, bands and qualification');
            details.append(summary);
            if (legend.note) {
                const note = document.createElement('div');
                note.textContent = say(legend.note);
                details.append(note);
            }
            if (surface.scientific_metadata || surface.qualification || surface.dataset_manifest) {
                const record = document.createElement('pre');
                record.style.cssText = 'white-space:pre-wrap;overflow-wrap:anywhere;font-size:10px';
                record.textContent = JSON.stringify({ role: surface.role || 'unrecorded', qualification: surface.qualification, dataset_manifest: surface.dataset_manifest, scientific_metadata: surface.scientific_metadata }, null, 2);
                details.append(record);
            }
            panel.append(details);
        }
    }
    // What a proposed hole's colour and drawing mean, and the classes of the holes shown with their
    // counts, in words.
    function proposedLegend() {
        if (!showHoles)
            return '';
        const shownHoles = holes.filter((o, i) => o.kind === 'proposed' && o.path && holeAreaShown(i));
        if (!shownHoles.length)
            return '';
        const counts = new Map();
        shownHoles.forEach(o => { const key = proposedKey(o.h.proposal); counts.set(key, (counts.get(key) || 0) + 1); });
        return `<div class="entry"><b>${escapeHTML(say('Proposed drill holes'))}</b><div>${proposedSwatch()}${escapeHTML(say('Proposed drill hole: planned, not drilled'))}</div>${Object.keys(PROPOSED_CLASSES).filter(k => counts.has(k)).map(k => `<div><small>${escapeHTML(say(PROPOSED_CLASSES[k]))} (${counts.get(k)})</small></div>`).join('')}${tierLegend(shownHoles)}<div><small>${escapeHTML(say("Line: the planned path. Sleeve: the predicted target interval, or a deposit-body hole's stretch through its body. Wider: the best-ranked hole of each drill calculation."))}</small></div></div>`;
    }
    // The tiers of the proposed holes shown other than target holes, each by the code its ids carry.
    function tierLegend(shown) {
        const tiers = new Set(shown.map(o => o.h.proposal?.tier || 'target'));
        return Object.keys(SceneInspection.TIER_KEYS).filter(t => tiers.has(t)).map(t => `<div><small>${escapeHTML(say(SceneInspection.TIER_KEYS[t]))}</small></div>`).join('');
    }
    // What the sleeves in the bodies' colours on the holes mean, while any is shown, with a swatch
    // of each colour shown.
    function crossingLegend() {
        const colours = [...new Set(crossings.filter(crossingShown).map(x => `rgb(${meshes[x.body].colour.map(v => Math.round(v * 255)).join(',')})`))];
        if (!colours.length)
            return '';
        return `<div class="entry"><div>${colours.map(c => `<span class="sw" style="background:${c}"></span>`).join('')}${escapeHTML(say("Hole interval inside a deposit body, in the body's colour"))}</div></div>`;
    }
    // The legend (SceneLegend): an entry for what each layer shown draws, in the layer tree's order
    // (proposed holes, deposit bodies, drilling, the magnetic, IP and coincidence models with their
    // ground images and sections, geochemistry, maps and remote sensing, areas and lines) and words.
    // A press on an entry hides its layers through the tree's ticks and keeps the entry, dimmed, to
    // show them again. The ground image's entry stays one element, so a reader holding it sees it
    // follow the choice.
    const LEGEND_PLACE = { proposed: 0, deposits: 1, drilling: 2, magnetics: 3, ip: 4, coincidence: 5, certainty: 6, geology: 7, geochemistry: 8, other: 8, remote_sensing: 9, maps: 9, context: 10 };
    let legend = null, surfaceEntry = null, groundRemembered = -1;
    const legendOrder = (category, rank) => (LEGEND_PLACE[category] ?? LEGEND_PLACE.other) * 1e7 + rank;
    // The legend lists what is on the screen (the owner's decision of 4 December 2026): a shell, a
    // deposit body, a section or a trench switched on whose box lies wholly outside the view is left
    // out of it while it does (a group of sections or trenches while all of them do), and a note at the legend's foot says how many are. A box is outside the view
    // when all eight of its corners lie beyond one and the same side of it (the camera's clip
    // space), so a box the camera is inside, or one that crosses the view's edge, is on the
    // screen; one whose geometry has not yet loaded counts as on it. The camera's moves rebuild
    // the legend only once they settle with another set of layers in view (followLegendView), so a
    // turn of the view does not rebuild it on every frame.
    function boxOnScreen(points) {
        if (!currentMvp || !points || !points.length)
            return true;
        const lo = [0, 1, 2].map(k => Math.min(...points.map(p => p[k]))), hi = [0, 1, 2].map(k => Math.max(...points.map(p => p[k]))), beyond = [0, 0, 0, 0, 0, 0];
        for (const e of [lo[0], hi[0]])
            for (const n of [lo[1], hi[1]])
                for (const z of [lo[2], hi[2]]) {
                    const c = mulVec(currentMvp, [...displayed(e, n, z), 1]);
                    for (let axis = 0; axis < 3; axis++) {
                        if (c[axis] < -c[3])
                            beyond[2 * axis]++;
                        if (c[axis] > c[3])
                            beyond[2 * axis + 1]++;
                    }
                }
        return !beyond.some(corners => corners === 8);
    }
    const inView = (key) => boxOnScreen(featurePoints(key));
    const texturedKey = (m) => `${isTrench(m) ? 'trench' : 'section'}:${m.index}`;
    function legendViewKey() {
        return [...meshes.map((_, i) => isOn(i) && !inView(`body:${i}`) ? i : -1).filter(i => i >= 0), '|',
            ...textured.map((m, k) => texturedVisible[m.toggle] && !inView(texturedKey(m)) ? k : -1).filter(k => k >= 0)].join(',');
    }
    let legendView = '', legendViewTimer = 0;
    function followLegendView() {
        if (!legend || legendViewKey() === legendView)
            return;
        clearTimeout(legendViewTimer);
        legendViewTimer = setTimeout(() => { if (legendViewKey() !== legendView)
            updateLegend(); }, 300);
    }
    // The ground image's list (Magnetics, IP or Maps and remote sensing) is where its entry stands.
    const DRAPE_PLACES = { magnetics: 'magnetics', ip: 'ip', '': 'maps' };
    // The legend follows every change of what is shown, and the tree's group ticks and counts with it.
    function updateLegend() {
        if (!switchingArea)
            syncGroups();
        const body = document.getElementById('legend-body');
        if (!body)
            return;
        let prefix = '';
        if (!document.getElementById('legend-layers'))
            body.innerHTML = '<div id="legend-actions" hidden></div><div class="note" id="legend-hint"></div><div id="legend-layers"></div><div id="legend-empty" class="note"></div>';
        if (!surfaceEntry) {
            surfaceEntry = document.createElement('div');
            surfaceEntry.className = 'entry';
            surfaceEntry.id = 'surface-entry';
            surfaceEntry.innerHTML = '<b id="surface-name"></b><div id="surface-legend"></div>';
        }
        const host = document.getElementById('legend-layers');
        if (!legend)
            legend = SceneLegend.install({ host, actions: document.getElementById('legend-actions'), tick: selector => hud.querySelector(selector),
                batch: change => { switchingArea = true; try {
                    change();
                }
                finally {
                    switchingArea = false;
                } draw(); }, refresh: updateLegend, say, format });
        legend.prune();
        if (surfaceIndex >= 0)
            legend.forget('ground');
        const hidden = new Set(legend.hidden), held = (key, selector) => !!legend.remembered(key)?.includes(selector);
        const entries = [], title = (words) => `<div class="entry"><b>${escapeHTML(words)}</b></div>`;
        syncCertainty();
        const rgb = (colour) => colour.map(v => Math.round(v * 255)), css = (colour) => `rgb(${rgb(colour).join(',')})`;
        // The ground image shown, or the one its entry hid, at the head of its list's place.
        const groundIndex = surfaceIndex >= 0 ? surfaceIndex : hidden.has('ground') ? groundRemembered : -1, sd = groundIndex >= 0 ? S.surfaces[groundIndex] : null;
        if (sd)
            entries.push({ key: 'ground', order: legendOrder(DRAPE_PLACES[drapeList(groundIndex)] ?? 'maps', 0), html: '<div id="surface-slot"></div>',
                own: { off: () => { groundRemembered = surfaceIndex; const list = hud.querySelector(`select[data-drape="${drapeList(surfaceIndex)}"]`); if (list) {
                        list.value = '-1';
                        list.dispatchEvent(new Event('change'));
                    } },
                    on: () => { if (groundRemembered < 0)
                        return; const list = hud.querySelector(`select[data-drape="${drapeList(groundRemembered)}"]`); if (list) {
                        list.value = String(groundRemembered);
                        list.dispatchEvent(new Event('change'));
                    } } } });
        // The proposed holes shown, all of them switched by their areas' ticks.
        const proposedTicks = Object.keys(proposedAreaOn).map(area => `input[data-proposed="${CSS.escape(area)}"]`);
        const proposed = proposedLegend();
        if (proposed || hidden.has('proposed-holes'))
            entries.push({ key: 'proposed-holes', order: legendOrder('proposed', 0), html: proposed || title(say('Proposed drill holes')), ticks: proposedTicks });
        // The drilled holes, their logs and the stretches of them inside the deposit bodies.
        const crossing = crossingLegend();
        if (crossing)
            entries.push({ key: 'crossings', order: legendOrder('drilling', 0), html: crossing });
        const holeTicks = AREAS.length ? Object.keys(holeAreaOn).map(area => `input[data-holes="${CSS.escape(area)}"]`) : ['#hol'], logs = drillLogs.legendHTML(showHoles && !!holeBuf);
        if (logs || hidden.has('holes'))
            entries.push({ key: 'holes', order: legendOrder('drilling', 1), html: logs || title(say('Drill holes')), ticks: holeTicks });
        // A ghost is not drawn in its swatch's colour, so its entry is dimmed as it is.
        // The shells on a fixed scale (color_ramps.SHELL_SCALES) share one entry a scale: the scale's
        // bar, with a tick over it at each level shown and a marker at the level of the shell whose
        // details are open, and a row for each shell. A shell on no scale has an entry of its own.
        const openShell = (() => { const match = /^(?:body|piece):(\d+)/.exec(openFeature() || ''); return match ? +match[1] : -1; })();
        const scaled = new Map();
        let offScreen = 0;
        const away = (i) => { if (isOn(i) && !inView(`body:${i}`)) {
            offScreen++;
            return true;
        } return false; };
        meshes.forEach((_, i) => {
            const scale = S.bodies[i].scale;
            if (!scale || !SHELL_SCALES[scale] || certaintyOf[i] >= 0 || isCoincidence(i) || isDeposit(i) || away(i))
                return;
            if (isOn(i) || held(`scale:${scale}`, `input[data-i="${i}"]`)) {
                if (!scaled.has(scale))
                    scaled.set(scale, []);
                scaled.get(scale).push(i);
            }
        });
        const barsDrawn = new Set();
        scaled.forEach((members, name) => {
            const shown = members.filter(isOn), first = members[0], key = `scale:${name}`;
            if (shown.length)
                barsDrawn.add(name);
            const rows = shown.map(i => { const bd = S.bodies[i]; return `<div class="${ghostBody(i) ? 'ghost' : ''}"><span class="sw" style="background:${swatchBackground(rgb(meshes[i].colour), !!meshes[i].stripes)}"></span>${escapeHTML(shellName(bd))}${scopeWhere(bd) ? ` <small>${escapeHTML(scopeWhere(bd))}</small>` : ''}</div>`; }).join('');
            entries.push({ key, order: legendOrder(categoryOf(S.bodies[first], 'body'), 1000 + first), ticks: members.map(i => `input[data-i="${i}"]`),
                html: `<div class="entry"><b>${escapeHTML(say(SCALE_TITLES[name] || name))}${shown.length ? ` (${shown.length})` : ''}</b>${shown.length ? scaleBar(name, shown, shown.includes(openShell) || certaintyOf[openShell] >= 0 ? openShell : -1) + rows : ''}</div>` });
        });
        meshes.forEach((m, i) => {
            const key = `body:${i}`;
            if (!(isOn(i) || hidden.has(key)) || certaintyOf[i] >= 0 || isCoincidence(i) || isDeposit(i))
                return;
            const bd = S.bodies[i];
            if (bd.scale && SHELL_SCALES[bd.scale] || away(i))
                return;
            entries.push({ key, order: legendOrder(categoryOf(bd, 'body'), 1000 + i), ticks: [`input[data-i="${i}"]`],
                html: `<div class="entry${ghostBody(i) ? ' ghost' : ''}"><span class="sw" style="background:${swatchBackground(rgb(m.colour), !!meshes[i].stripes)}"></span>${escapeHTML(shellName(bd))}${scopeWhere(bd) ? ` <small>${escapeHTML(scopeWhere(bd))}</small>` : ''}</div>` });
        });
        // While a magnetic shell drawn as its solid inside the depth of investigation is switched on, a
        // note after the magnetic shells says the solids stop there and what the model holds below it
        // (the owner's decision of 4 December 2026), with the dotted swatch of the parts beyond it while
        // they are drawn, else how to draw them. It is a note, not a switch.
        const judgedMagnetic = meshes.map((_, i) => i).filter(i => certaintyOf[i] < 0 && isOn(i) && inView(`body:${i}`) && !!S.bodies[i].inside_doi_basis && MAGNETIC_QUANTITIES.has(String(S.bodies[i].quantity || '').toLowerCase()));
        if (judgedMagnetic.length) {
            const dotted = judgedMagnetic.find(beyondShown), offered = S.bodies.some(bd => bd.beyond_doi_basis);
            entries.push({ key: 'magnetic-doi', order: legendOrder('magnetics', 900000), html: `<div class="entry"><b>${escapeHTML(say('Depth of investigation'))}</b>`
                    + `<div><small>${escapeHTML(say("The magnetic solids stop at their model's depth of investigation. Below it the model also holds susceptibility above the shell's level, which the readings constrain too weakly to draw as a body."))}</small></div>`
                    + (dotted !== undefined ? `<div><span class="sw" style="background:${swatchBackground(rgb(meshes[dotted].colour), !!meshes[dotted].stripes, true)}"></span>${escapeHTML(say("Dotted, in its shell's colour: below the depth of investigation, not a body"))}</div>`
                        : offered ? `<div><small>${escapeHTML(say('Show the magnetic models below their depth of investigation, under Geophysics, draws it dotted.'))}</small></div>` : '') + '</div>' });
        }
        // The coincidence volumes share one entry, and the extent drawn of the shells whose models hold
        // their ensembles one more, while it is not the shell.
        const coincident = meshes.map((m, i) => ({ m, i })).filter(({ i }) => isCoincidence(i) && !(visible[i] && away(i)) && (visible[i] || held('coincidence', `input[data-i="${i}"]`)));
        if (coincident.length)
            entries.push({ key: 'coincidence', order: legendOrder('coincidence', 0), ticks: coincident.map(({ i }) => `input[data-i="${i}"]`),
                html: `<div class="entry"><span class="sw" style="background:${css(coincident[0].m.colour)}"></span>${escapeHTML(say('Magnetic and chargeable coincidence'))} (${coincident.length})<div><small>${escapeHTML(say('Drawn solid: lower Shell opacity, under Display, to see them inside the shells.'))}</small></div></div>` });
        // The deposit bodies shown share one entry in four groups: what was measured, a row for each
        // quantity's fill among them while they are filled by quantity; the deposit type, a row for
        // each leading deposit model among them, a dot in its colour as on the labels (a square while
        // the reader fills the bodies by deposit model); the evidence, a row for each band of white
        // glow; and how many of them their run ranks barren ground first. Each body is named by its
        // label above it.
        const deposits = meshes.map((m, i) => ({ m, i })).filter(({ i }) => visible[i] && isDeposit(i) && !away(i));
        if (deposits.length) {
            const models = new Map(), fills = new Map(), bands = new Map();
            let barren = 0, barrenGlowing = 0;
            deposits.forEach(({ m, i }) => {
                const deposit = S.bodies[i].deposit, key = deposit.leading?.model || '', row = models.get(key) || { colour: modelColour(i) ?? m.colour, label: deposit.leading?.label || 'no deposit model ranked', count: 0 };
                row.count++;
                models.set(key, row);
                if (deposit.fill && !colourByModel) {
                    const fill = fills.get(deposit.fill) || { colour: m.colour, count: 0 };
                    fill.count++;
                    fills.set(deposit.fill, fill);
                }
                const band = glowOf(i) > 0 ? deposit.glow ?? deposit.evidence ?? '' : 'none';
                bands.set(band, (bands.get(band) || 0) + 1);
                if (barrenFirst(i)) {
                    barren++;
                    if (glowOf(i) > 0)
                        barrenGlowing++;
                }
            });
            const glowSwatch = (band) => `<span class="sw${band === 'none' ? '' : ' glow'}" style="background:#3a3d42;--glow:rgba(${rgb(GLOW_RGB).join(',')},${band === 'none' ? 0 : GLOW[band]})"></span>`;
            const dotted = fills.size > 0;
            entries.push({ key: 'deposits', order: legendOrder('deposits', 0), ticks: deposits.map(({ i }) => `input[data-i="${i}"]`), html: `<div class="entry"><b>${escapeHTML(say('Deposit-hypothesis bodies'))} (${deposits.length})</b>`
                    + (dotted ? `<div class="grp">${escapeHTML(say('Measured quantity (fill)'))}</div>`
                        + Object.keys(FILL_NAMES).filter(fill => fills.has(fill)).map(fill => `<div><span class="sw" style="background:${css(fills.get(fill).colour)}"></span>${escapeHTML(say(FILL_NAMES[fill]))} (${fills.get(fill).count})</div>`).join('') : '')
                    + `<div class="grp">${escapeHTML(say(dotted ? 'Deposit type (dot on the label)' : 'Deposit type (colour)'))}</div>`
                    + [...models.values()].map(row => `<div><span class="sw${dotted ? ' dot' : ''}" style="background:${css(row.colour)}"></span>${escapeHTML(say(row.label))} (${row.count})</div>`).join('')
                    + `<div class="grp">${escapeHTML(say('Evidence (white glow)'))}</div>`
                    + ['very strong', 'strong', 'positive', 'none'].filter(band => bands.has(band)).map(band => `<div>${glowSwatch(band)}${escapeHTML(say(band === 'none' ? EVIDENCE_NONE : SceneInspection.EVIDENCE_WORDS[band]))} (${bands.get(band)})</div>`).join('')
                    + `<div><small>${escapeHTML(say("The white glow is the leading deposit model's Bayes factor against barren ground (Kass and Raftery, 1995), whatever the colour."))}</small></div>`
                    + (barren ? `<div class="grp">${escapeHTML(say('Barren ground ranked first'))}</div><div>${escapeHTML(format('Barren ground ranked first, drawn as the rest: {0}, {1} of them glowing', barren, barrenGlowing))}</div>` : '')
                    + `<div><small>${escapeHTML(say("Each labelled with its rank in its area, its leading deposit model, that model's relative weight and its band of evidence, and barren ground first with barren ground's weight after them where the run ranks barren ground first. Drawn solid where they glow and see-through where they do not; the shells of their inversions open hidden, a tick away."))}</small></div>`
                    + (dotted ? `<div><small>${escapeHTML(say("Filled in the colour of the quantity each was found in, one colour for each quantity and not by value. Colour bodies by deposit model, under Display, fills them in their models' colours instead."))}</small></div>` : '') + '</div>' });
        }
        else if (hidden.has('deposits'))
            entries.push({ key: 'deposits', order: legendOrder('deposits', 0), ticks: [], html: title(say('Deposit-hypothesis bodies')) });
        if (shellExtent !== 'shell' && ensemble.some((has, i) => has && !!shellOn[i]))
            entries.push({ key: 'certainty', order: legendOrder('certainty', 0),
                html: `<div class="entry"><b>${escapeHTML(say('How certain each body is'))}</b><div>${escapeHTML(say(EXTENTS[shellExtent]))}</div><div><small>${escapeHTML(say("Drawn solid in its shell's colour in place of each shell switched on whose model holds its ensemble."))}</small></div></div>` });
        // A group the tree lists under several areas, and an outline layer listed once per area under
        // one name, keep one legend entry each, over the members shown.
        const toggleTick = (m) => `input[data-tx="${CSS.escape(m.toggle)}"]`;
        Object.keys(texturedGroups).forEach(g => {
            const key = `group:${g}`, members = texturedGroups[g].filter(i => !isProposedTrench(textured[i])), shown = members.filter(i => texturedVisible[textured[i].toggle] && (inView(texturedKey(textured[i])) || (offScreen++, false)));
            const kept = hidden.has(key) ? members.filter(i => held(key, toggleTick(textured[i]))) : [];
            if (!shown.length && !kept.length)
                return;
            const first = textured[(shown.length ? shown : kept)[0]];
            entries.push({ key, order: legendOrder(isTrench(first) ? 'drilling' : categoryOf(S.textured[first.index], 'textured'), 200000 + first.index), ticks: [...new Set((shown.length ? shown : kept).map(i => toggleTick(textured[i])))],
                html: shown.length ? `<div class="entry"><b>${escapeHTML(say(g))}</b>${legendHTML(shown, barsDrawn)}</div>` : title(say(g)) });
            // Under the first group of sections shown that has each line's own stretch besides, the switch
            // between that stretch and the shells' fixed scale.
            if (shown.some(i => S.textured[i].stretch_image) && !entries.some(entry => entry.key === 'section-stretch'))
                entries.push({ key: 'section-stretch', order: legendOrder(categoryOf(S.textured[first.index], 'textured'), 200000 + first.index) + 0.5,
                    html: `<div class="entry"><label class="switch"><input type="checkbox" role="switch" id="section-stretch"${sectionStretch ? ' checked' : ''}><span>${escapeHTML(say('Stretch each section'))}</span></label><div><small>${escapeHTML(say(sectionStretch ? "Each section on its own 2nd-98th percentile stretch in its palette's full colour, as the IP packages draw it." : "Off: every section on the fixed scale its quantity's shells are coloured on, in their colours."))}</small></div></div>` });
        });
        // The proposed trenches shown share one entry: one colour, planned and not dug.
        const planned = textured.filter(m => isProposedTrench(m) && (texturedVisible[m.toggle] || held('proposed-trenches', toggleTick(m))));
        if (planned.length) {
            const shownPlanned = planned.filter(m => texturedVisible[m.toggle]), c = S.textured[planned[0].index].trench.outline_rgb || [0.19, 0.16, 1];
            entries.push({ key: 'proposed-trenches', order: legendOrder('drilling', 300000), ticks: [...new Set(planned.map(toggleTick))],
                html: `<div class="entry"><b>${escapeHTML(say('Proposed trenches'))} (${shownPlanned.length || planned.length})</b><div><span class="sw" style="background:${css(c)}"></span>${escapeHTML(say('Proposed trench: planned, not dug'))}</div><div><small>${escapeHTML(say("Cut into the ground at the design's depth and width, pits as square pits; a dashed line where nothing is dug. Labelled with its id."))}</small></div></div>` });
        }
        // A dotted outline's swatch is a row of its dots on a chip of light ground, as it is drawn on the
        // ground image; the panel's own dark ground would hide black dots.
        const outlines = new Map();
        (S.overlays || []).forEach((ov, oi) => {
            const name = ov.name || ov.title || '', key = `outline:${name}`, tick = `input[data-ov="${oi}"]`;
            if (!overlayVisible[oi] && !held(key, tick))
                return;
            const entry = outlines.get(name) || { classes: [], dotted: ov.line_style === 'dotted', ticks: [], category: categoryOf(ov, 'overlay'), first: oi };
            outlines.set(name, entry);
            entry.ticks.push(tick);
            ov.classes.forEach(c => { const kept = entry.classes.find(k => k.key === c.key); if (kept)
                kept.count += c.count;
            else
                entry.classes.push({ ...c }); });
        });
        outlines.forEach(({ classes, dotted, ticks, category, first }, name) => {
            entries.push({ key: `outline:${name}`, order: legendOrder(category, 400000 + first), ticks,
                html: `<div class="entry"><b>${escapeHTML(say(name))}</b>${classes.slice(0, 8).map(c => { const k = css(c.colour); return `<div><span class="sw${dotted ? ' dotted' : ''}" style="${dotted ? `--dot:${k}` : `background:${k}`}"></span>${escapeHTML(say(c.label))} (${escapeHTML(c.count)})</div>`; }).join('')}</div>` });
        });
        if (isolated)
            prefix = `<div class="entry"><b>${escapeHTML(format('Isolated: {0}', isolatedName()))}</b><div><small>${escapeHTML(say('The other shells and surfaces are drawn as faint ghosts and cannot be picked.'))}</small></div></div>`;
        // The ground image's own element is kept beside the list while no entry holds it.
        body.prepend(surfaceEntry);
        surfaceEntry.hidden = !sd;
        legend.render(prefix, entries);
        document.getElementById('section-stretch')?.addEventListener('change', event => setSectionStretch(event.target.checked));
        if (sd)
            document.getElementById('surface-slot')?.replaceWith(surfaceEntry);
        document.getElementById('surface-name').textContent = sd ? say(sd.name) : '';
        updateSurfaceLegend(groundIndex);
        document.getElementById('legend-hint').textContent = entries.some(entry => entry.ticks?.length || entry.own) ? say('A press on an entry hides its layers; another shows them again.') : '';
        // The legend is a panel of the action bar, offered whatever is shown; with nothing shown that
        // has a colour to explain it says so rather than open empty.
        const empty = document.getElementById('legend-empty');
        empty.hidden = !!entries.length || !!prefix || !!offScreen;
        empty.textContent = say('No layer shown has a legend.');
        const outside = document.getElementById('legend-away') || document.createElement('div');
        outside.id = 'legend-away';
        outside.className = 'note';
        body.append(outside);
        outside.hidden = !offScreen;
        outside.textContent = offScreen === 1 ? say('One layer shown lies outside the view and is not listed.') : format('{0} layers shown lie outside the view and are not listed.', offScreen);
        legendView = legendViewKey();
    }
    // The toolbar: where to go, which way to look, the tools and the language.
    const openingArea = (() => { let best = -1, size = Infinity; (S.focus_areas || []).forEach((a, i) => { const [w, s, e, n] = a.bounds; if (O[0] >= w && O[0] <= e && O[1] >= s && O[1] <= n && (e - w) * (n - s) < size) {
        best = i;
        size = (e - w) * (n - s);
    } }); return best; })();
    const VIEWS = { plan: [0, 0], n: [0, 1.5707], s: [Math.PI, 1.5707], e: [Math.PI / 2, 1.5707], w: [-Math.PI / 2, 1.5707], oblique: [0.6, 0.9] };
    let tableOn = false, inspecting = false;
    const toolbar = document.getElementById('toolbar'), actionBar = document.getElementById('action-bar'), dock = document.getElementById('dock');
    const tooltip = document.getElementById('tooltip');
    SceneToolbar.install(toolbar, tooltip);
    SceneToolbar.install(actionBar, tooltip, 'right');
    SceneToolbar.install(dock.querySelector('.dock-header'), tooltip);
    function buildToolbar() {
        document.getElementById('toolbar-title').textContent = say(S.project || '');
        nameThePage();
        document.querySelectorAll('[data-say]').forEach(el => { el.textContent = say(el.dataset.say); });
        document.querySelectorAll('[data-letter]').forEach(el => { el.textContent = letter(el.dataset.letter); });
        document.querySelectorAll('[data-label]').forEach(el => { el.setAttribute('aria-label', say(el.dataset.label)); });
        SceneToolbar.relabel(document);
        panels.relabel();
        document.querySelectorAll('#toolbar [data-language]').forEach(el => el.setAttribute('aria-pressed', String(el.dataset.language === SceneI18n.language)));
        const go = document.getElementById('goto'), areas = S.focus_areas || [];
        go.closest('label').hidden = !areas.length || localHole;
        document.querySelector('#toolbar .search').hidden = localHole;
        const chosen = go.value;
        go.innerHTML = (openingArea < 0 ? '<option value="-1">—</option>' : '') + areas.map((a, i) => `<option value="${i}">${escapeHTML(say(a.name))}</option>`).join('');
        go.value = chosen || String(openingArea);
        fitList(go);
        menuLists(toolbar);
    }
    // A list whose choices open as Blueprint's menu (the style's appearance: base-select) is as wide
    // as the choice it shows, where the browser's own list is as wide as its longest; Go to keeps the
    // width of its longest area's name, so the toolbar does not move as the reader goes from one area
    // to another.
    function fitList(select) {
        const style = getComputedStyle(select), context = document.createElement('canvas').getContext('2d');
        if (!context || style.display === 'none')
            return;
        context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
        const widest = Math.max(0, ...Array.from(select.options, option => context.measureText(option.text).width));
        const sides = ['paddingLeft', 'paddingRight', 'borderLeftWidth', 'borderRightWidth'];
        select.style.width = `${Math.ceil(widest + sides.reduce((sum, side) => sum + (parseFloat(style[side]) || 0), 0))}px`;
    }
    // The part of the canvas no panel covers: right of the action bar and the panel open beside it,
    // between the toolbar and the status bar, in normalised device coordinates, which the opening
    // view and Go to frame within.
    function openArea() {
        const host = canvas.getBoundingClientRect(), w = Math.max(1, host.width), h = Math.max(1, host.height);
        const edge = (id) => { const element = document.getElementById(id); if (!element || element.hidden || element.style.display === 'none')
            return null; const box = element.getBoundingClientRect(); return box.width > 0 && box.height > 0 ? box : null; };
        const side = ['action-bar', 'dock'].map(edge).reduce((most, box) => box ? Math.max(most, box.right - host.left) : most, 0), bar = edge('toolbar'), status = edge('coords'), margin = 12;
        const left = side + margin, top = bar ? bar.bottom - host.top + margin : margin, bottom = status ? status.top - host.top - margin : h - margin, right = w - margin;
        if (right - left < w * 0.3 || bottom - top < h * 0.3)
            return [-1, -1, 1, 1];
        return [left / w * 2 - 1, 1 - bottom / h * 2, right / w * 2 - 1, 1 - top / h * 2];
    }
    // The tools' panels and the isolation banner stand in the middle of the part of the page the
    // action bar and its panel leave free, so that they cover neither.
    function freeLeft() {
        const side = ['action-bar', 'dock'].map(id => document.getElementById(id)).filter(element => !element.hidden).reduce((most, element) => Math.max(most, element.getBoundingClientRect().right), 0);
        document.documentElement.style.setProperty('--free-left', `${Math.round(side)}px`);
    }
    // Points scene-relative in displayed metres, as the camera works.
    const displayed = (e, n, z) => [e - O[0], n - O[1], (z - O[2]) * vexag];
    // The licence as the view opens on it: its boundary on the ground, or the ground grid's extent
    // where it records none, takes OPENING_FILL of the open part of the canvas across or up, at the
    // oblique angle, and the box everything is drawn in (the ground grid down to the floor) fits
    // within it, so the reader opens on the licence rather than on the dark around it.
    const OPENING_FILL = 0.8, BOX_FILL = 0.94;
    function openingView() {
        camera.reset();
        const ring = (S.boundary || []).flat();
        const licence = (ring.length ? ring : [[GEXT[0], GEXT[1]], [GEXT[2], GEXT[1]], [GEXT[2], GEXT[3]], [GEXT[0], GEXT[3]]]).map(([e, n]) => displayed(e, n, GZ(e, n)));
        const box = sceneCorners().map(p => [p[0], p[1], p[2]]);
        camera.fit([{ points: licence, fill: OPENING_FILL }, { points: box, fill: BOX_FILL }], canvas.clientWidth / Math.max(1, canvas.clientHeight), openArea());
        camera.keepHome();
    }
    // Go to frames the area's ground and the ground beneath it down to the core depth the bodies are
    // contoured to, as the opening view frames the licence.
    document.getElementById('goto').addEventListener('change', e => {
        const a = (S.focus_areas || [])[+e.target.value];
        if (!a)
            return;
        const [w, s, east, n] = a.bounds;
        const corners = [[w, s], [east, s], [east, n], [w, n]], depth = Math.max(FLOOR_M, 0);
        camera.fit([{ points: corners.flatMap(([x, y]) => [displayed(x, y, GZ(x, y)), displayed(x, y, GZ(x, y) - depth)]), fill: OPENING_FILL }], canvas.clientWidth / Math.max(1, canvas.clientHeight), openArea());
        draw();
    });
    document.querySelectorAll('#toolbar [data-view]').forEach(button => button.addEventListener('click', () => { const [yaw, pitch] = VIEWS[button.dataset.view]; camera.orient(yaw, pitch); draw(); }));
    document.getElementById('view-reset').addEventListener('click', () => { openingView(); const go = document.getElementById('goto'); if (openingArea >= 0)
        go.value = String(openingArea); draw(); });
    document.querySelectorAll('#toolbar [data-language]').forEach(button => button.addEventListener('click', () => SceneI18n.set(button.dataset.language)));
    function buildAbout() {
        const about = document.getElementById('about');
        about.innerHTML = `<h2>${escapeHTML(say(S.title || S.project || ''))}</h2><div class="grpnote">${escapeHTML(say(S.status || ''))} · ${escapeHTML(say('Run'))} ${escapeHTML(S.run_id)}</div>`
            + `<div class="grpnote"><b>${escapeHTML(say('Controls'))}</b><br>${escapeHTML(say('Left-drag: rotate | Right-drag / Shift-drag / middle-drag: pan | Wheel: zoom | R: reset view | H: panels'))}<br>${escapeHTML(say('? lists the keyboard shortcuts.'))}<br>${escapeHTML(say('Click a feature for its details. Esc returns to the overview.'))}<br>${escapeHTML(say('Rest the pointer on a hole, trench, body or line for a card of its name and key values; its details, which the layer tree also opens, hold the same and more.'))}</div>`
            + `<section id="scene-qualifications"><div class="grp">${escapeHTML(say('Notes'))}</div>${qualifications()}</section>`
            + `<div class="grpnote credits">${escapeHTML(say('Icons and interface colours: Blueprint, by Palantir Technologies, under the Apache License 2.0.'))}</div><button type="button" id="about-close">${escapeHTML(say('Close'))}</button>`;
        document.getElementById('about-close').addEventListener('click', () => about.close());
    }
    document.getElementById('about-open').addEventListener('click', () => { const about = document.getElementById('about'); if (typeof about.showModal === 'function')
        about.showModal();
    else
        about.setAttribute('open', ''); });
    // The keyboard's shortcuts, listed on ? as Blueprint's hotkeys dialog lists them: each group of
    // keys where they work, each key a key cap beside what it does. They are the keys the page and
    // its panels already answer; the list is written in the page's language.
    const SHORTCUTS = [
        ['Anywhere in the view', [[['?'], 'Show the keyboard shortcuts'], [['H'], 'Show or hide the panel'], [['R'], 'Back to the opening view'],
                [['Esc'], 'Close the details, the menu or the isolation, or clear the measured points']]],
        ['The strip of panels', [[['↑', '↓'], 'Move to the next or last panel'], [['Home', 'End'], 'Move to the first or last panel'], [['Enter'], 'Open or close the panel'], [['Esc'], 'Close the panel']]],
        ['The layer tree', [[['↓', '↑'], 'Move to the next or last heading or control shown'], [['→'], 'Open a group, or move into it'], [['←'], 'Fold a group, or move out to its heading'],
                [['Space'], 'Tick or untick'], [['Esc'], 'Clear the filter']]],
        ['The search box', [[['↓', '↑'], 'Mark the next or last match'], [['Enter'], 'Show the marked match'], [['Esc'], 'Close the list, then empty the box']]],
        ['The legend', [[['Enter'], 'Hide or show the layers of the entry'], [['Space'], 'Hide or show the layers of the entry']]],
    ];
    function buildShortcuts() {
        const dialog = document.getElementById('shortcuts');
        dialog.innerHTML = `<h2 id="shortcuts-title">${escapeHTML(say('Keyboard shortcuts'))}</h2>` + SHORTCUTS.map(([group, keys]) => `<div class="grp">${escapeHTML(say(group))}</div>`
            + keys.map(([caps, does]) => `<div class="hotkey"><span>${escapeHTML(say(does))}</span><span class="combo">${caps.map(cap => `<kbd>${escapeHTML(say(cap))}</kbd>`).join('')}</span></div>`).join('')).join('')
            + `<button type="button" id="shortcuts-close">${escapeHTML(say('Close'))}</button>`;
        document.getElementById('shortcuts-close').addEventListener('click', () => dialog.close());
    }
    function openShortcuts() {
        const dialog = document.getElementById('shortcuts');
        if (dialog.open)
            return;
        if (typeof dialog.showModal === 'function')
            dialog.showModal();
        else
            dialog.setAttribute('open', '');
    }
    // The status bar: coordinate system, the ground under the cursor and the vertical exaggeration.
    const depthPicker = ownWebGL(() => SceneTools.depthPicker(gl));
    // What is drawn and picked, each with the layer it belongs to (a shell's, a surface's, the
    // ground's, a textured mesh's or the drill holes'), which the status bar names.
    function pickLayers() {
        const list = [];
        meshes.forEach((m, i) => { if (visible[i] && !ghostBody(i))
            list.push({ key: `body:${i}`, mesh: m }); if (beyondShown(i) && !ghostBody(i))
            list.push({ key: `beyond:${i}`, mesh: m.beyond }); });
        geoMeshes.forEach((m, i) => { if (geoVisible[i] && !ghostGeology(i))
            list.push({ key: `geology:${i}`, mesh: m }); });
        // The ground is picked where it is drawn: at ground opacity 0 the cursor, the measure and the
        // camera find what lies beneath it.
        const ground = drawnGround();
        if (ground)
            list.push({ key: 'ground', mesh: { vb: ground.shape.vb, ib: ground.shape.ib, count: ground.shape.count, type: ground.shape.type } });
        textured.forEach(m => { if (texturedVisible[m.toggle])
            list.push({ key: `textured:${m.index}`, mesh: m }); });
        if (showHoles)
            [...histMeshes, ...propMeshes, ...drillLogs.meshes].forEach(m => { if (m)
                list.push({ key: 'drill', mesh: m }); });
        return list;
    }
    function pickMeshes() { return pickLayers().map(layer => layer.mesh); }
    // Every pick follows a drawn frame, which set currentMvp.
    function pickView() { return { mvp: currentMvp, vexag, revision: sceneRevision, clip, meshes: pickMeshes }; }
    // The layer drawn nearest the eye under the pointer (SceneProbe.layerPicker), found from the same
    // meshes as the point itself, and what a ground image holds in the cell there.
    const layerPicker = ownWebGL(() => SceneProbe.layerPicker(gl)), drapeReader = SceneProbe.drapeReader(S.surfaces || [], () => { if (cursor)
        updateStatus(); });
    let cursorLayer = '';
    let cursor = null, cursorTimer = 0;
    function grouped(v) { return Math.round(v).toLocaleString('en-US'); }
    // Each fact a span of its own, which the style parts with a thin rule; the point under the
    // cursor, the one that changes, in the brighter text.
    function updateStatus() {
        const el = document.getElementById('coords');
        const span = (text, className = '') => { const item = document.createElement('span'); item.textContent = text; if (className)
            item.className = className; return item; };
        if (localHole) {
            el.replaceChildren(...format('LOCAL metres | X {0}..{1} Y {2}..{3} Z {4}..{5} | Relative origin, not surveyed RL | vertical x{6}', B.emin.toFixed(0), B.emax.toFixed(0), B.nmin.toFixed(0), B.nmax.toFixed(0), B.zmin.toFixed(0), B.zmax.toFixed(0), vexag.toFixed(1)).split(' | ').map(text => span(text)));
            return;
        }
        const here = cursor ? `${letter('E')} ${grouped(cursor[0] + O[0])}  ${letter('N')} ${grouped(cursor[1] + O[1])}  ${say('RL')} ${(cursor[2] + O[2]).toFixed(0)} m` : '—';
        const reading = cursor ? cursorReading(cursor) : '', below = cursor ? belowGround(cursor) : '';
        el.replaceChildren(span(SceneTools.crsName(S)), ...(heights() ? [span(heights())] : []), span(`${say('Cursor')}: ${here}`, cursor ? 'here' : ''), ...(below ? [span(below, 'here depth')] : []), ...(reading ? [span(reading, 'here value')] : []), span(`${say('VE')} ×${vexag.toFixed(1)}`));
    }
    // How far the point lies below the ground the view draws at its easting and northing (the
    // terrain grid's flat triangles, drawnZ), to the metre; nothing beyond the terrain grid.
    function belowGround(point) {
        if (!GRID)
            return '';
        const east = point[0] + O[0], north = point[1] + O[1], g = GRID, last = g.x.length - 1, top = g.y.length - 1;
        if (east < g.x[0] || east > g.x[last] || north < g.y[0] || north > g.y[top])
            return '';
        const depth = Math.round(drawnZ(east, north) - (point[2] + O[2]));
        return depth === 0 ? say('at the ground') : depth > 0 ? format('{0} m below ground', grouped(depth)) : format('{0} m above ground', grouped(-depth));
    }
    // What is drawn under the pointer, nearest the eye: a ground image's value in the cell holding the
    // point (or its class, or what it is where the page holds only its colours), a shell's quantity
    // and level, a surface's, section's or trench's name.
    function cursorReading(point) {
        const east = point[0] + O[0], north = point[1] + O[1];
        if (cursorLayer === 'ground') {
            if (surfaceIndex < 0)
                return say('Terrain');
            const name = say(S.surfaces[surfaceIndex].name), r = drapeReader.read(surfaceIndex, east, north);
            // A ratio or index records its unit as 1, which is not written after the value.
            if (r.kind === 'value') {
                const unit = r.unit && r.unit !== '1' ? ' ' + say(r.unit) : '';
                return `${name}: ${r.value}${unit}${r.cell !== undefined ? ' ' + format('(cell value {0})', r.cell + unit) : ''}`;
            }
            if (r.kind === 'class')
                return `${name}: ${say(r.label)}`;
            return r.kind === 'outside' ? say('Terrain') : `${name}: ${say(r.kind === 'none' ? 'no value here' : r.kind === 'image' ? 'image' : r.kind === 'loading' ? 'reading…' : 'its values could not be read')}`;
        }
        if (cursorLayer.startsWith('body:')) {
            const bd = S.bodies[+cursorLayer.slice(5)];
            return shellName(bd) + (scopeWhere(bd) ? ` · ${scopeWhere(bd)}` : '');
        }
        if (cursorLayer.startsWith('beyond:')) {
            const bd = S.bodies[+cursorLayer.slice(7)];
            return shellName(bd) + (scopeWhere(bd) ? ` · ${scopeWhere(bd)}` : '') + ` · ${say('below the depth of investigation')}`;
        }
        if (cursorLayer.startsWith('geology:'))
            return geoMeshes[+cursorLayer.slice(8)].name;
        // three.js names a trench by its details' key, the page's own WebGL by its layer's.
        const layer = cursorLayer.startsWith('trench:') ? `textured:${cursorLayer.slice(7)}` : cursorLayer;
        if (layer.startsWith('textured:')) {
            const record = S.textured[+layer.slice(9)], trench = record.trench;
            if (trench)
                return `${trench.id} · ${say(trench.proposed ? 'Proposed trench' : trench.historical ? 'Historical trench' : 'Dug trench')}`;
            return `${say(record.group || record.name)} · ${say('image')}`;
        }
        if (cursorLayer.startsWith('hole:'))
            return `${S.drillholes[+cursorLayer.slice(5)].id} · ${say('Drill hole')}`;
        // three.js names a drill log, a core pXRF track or a point log by its details' key.
        const log = /^(interval|point|track):/.test(cursorLayer) ? drillLogs.picks.find(p => p.key === cursorLayer) : undefined;
        if (log?.hole != null)
            return `${S.drillholes[log.hole].id} · ${say('Drill hole')}`;
        if (cursorLayer === 'drill' || log)
            return say('Drill hole');
        return '';
    }
    // What the heights are measured from, where the terrain declares it.
    function heights() { const d = S.frame && S.frame.vertical_datum; return d ? `${say('RL')} ${d}` : ''; }
    // The point under the pointer follows it while it moves: read at most once every CURSOR_MS,
    // and once more where it comes to rest, so the reading never lags the last position. (Waiting
    // for the pointer to rest before reading, as the view once did, left the reading still while
    // it moved: the owner's report of 2 December 2026.)
    const CURSOR_MS = 60;
    let cursorRead = 0, cursorAt = null;
    function readCursor() {
        cursorTimer = 0;
        if (!cursorAt || !currentMvp || contextLost)
            return;
        cursorRead = performance.now();
        if (engineName === 'three') {
            const hit = threePick(cursorAt[0], cursorAt[1]);
            cursor = hit?.point ?? null;
            cursorLayer = hit?.key ?? '';
            updateStatus();
            return;
        }
        const layers = pickLayers(), view = { ...pickView(), meshes: () => layers.map(layer => layer.mesh) };
        cursor = depthPicker.pick(view, cursorAt[0], cursorAt[1]);
        const index = cursor ? layerPicker.pick(view, cursorAt[0], cursorAt[1]) : -1;
        cursorLayer = index >= 0 && index < layers.length ? layers[index].key : '';
        // The drill holes are drawn as one mesh a campaign, so the hole is found by the inspector's own
        // pick, here rather than while a frame is drawn, which the status bar is written in.
        if (cursorLayer === 'drill' && inspector) {
            const hole = inspector.pick(cursorAt[0], cursorAt[1], key => key.startsWith('hole:'));
            if (hole)
                cursorLayer = hole.key;
        }
        updateStatus();
    }
    canvas.addEventListener('pointermove', e => {
        if (e.buttons)
            return;
        cursorAt = [e.clientX, e.clientY];
        if (cursorTimer)
            return;
        const wait = CURSOR_MS - (performance.now() - cursorRead);
        if (wait <= 0)
            readCursor();
        else
            cursorTimer = setTimeout(readCursor, wait);
    });
    canvas.addEventListener('pointerleave', () => { clearTimeout(cursorTimer); cursorTimer = 0; cursorAt = null; cursor = null; updateStatus(); });
    // North arrow and scale bar, both read at the point the camera looks at.
    let compassAngle = 0, scaleState = null;
    function updateCompass() {
        const box = document.getElementById('compass');
        if (localHole) {
            box.hidden = true;
            return;
        }
        const t = camera.target, c = [t[0] + O[0], t[1] + O[1], t[2] / vexag + O[2]], L = Math.max(1, span / 20);
        const p0 = project(c[0], c[1], c[2]), pn = project(c[0], c[1] + L, c[2]), pe = project(c[0] + L, c[1], c[2]);
        if (!p0 || !pn || !pe)
            return;
        compassAngle = Math.atan2(pn.x - p0.x, -(pn.y - p0.y));
        document.getElementById('north-arrow').setAttribute('transform', `rotate(${(compassAngle * 180 / Math.PI).toFixed(1)})`);
        const perMetre = Math.max(Math.hypot(pe.x - p0.x, pe.y - p0.y), Math.hypot(pn.x - p0.x, pn.y - p0.y)) / L, length = SceneTools.niceLength(110 / perMetre);
        if (!length || !isFinite(perMetre))
            return;
        scaleState = { px: length * perMetre, label: length >= 1000 ? `${length / 1000} km` : `${length} m` };
        document.getElementById('scale-bar').style.width = `${scaleState.px.toFixed(0)}px`;
        document.getElementById('scale-text').textContent = `${scaleState.label} · ${say('scale at the view centre')}`;
    }
    // The overview map (SceneMinimap), a panel of the action bar: the licence in plan with its
    // outlines, the camera and the ground it sees. A click there looks at that place. A local hole
    // log has no plan to show, and its bar offers no map.
    const minimapHost = document.getElementById('minimap');
    function mapExtent() {
        const points = (S.boundary || []).flat();
        if (!points.length)
            return GEXT;
        const box = points.reduce((b, p) => [Math.min(b[0], p[0]), Math.min(b[1], p[1]), Math.max(b[2], p[0]), Math.max(b[3], p[1])], [Infinity, Infinity, -Infinity, -Infinity]), pad = 0.03 * Math.max(box[2] - box[0], box[3] - box[1]);
        return [box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad];
    }
    const minimap = localHole ? null : SceneMinimap.create(minimapHost, mapExtent(), (e, n) => { camera.lookAt([e - O[0], n - O[1], (GZ(e, n) - O[2]) * vexag]); draw(); });
    // The licence boundary over the outlines the Areas and lines group holds (the areas, the IP lines),
    // each in its own colour and, the areas', dotted, whether or not the 3-D view shows them.
    function minimapLines() {
        const lines = [], css = (c) => `rgb(${c.map(v => Math.round(v * 255)).join(',')})`;
        (S.overlays || []).forEach((ov, oi) => {
            if (categoryOf(ov, 'overlay') !== 'context')
                return;
            const rings = Array.isArray(ov.rings) ? ov.rings : overlayRings[oi];
            if (!rings)
                return;
            const colours = {};
            ov.classes.forEach(c => { colours[c.key] = c.colour; });
            rings.forEach(r => lines.push({ points: r.pts, colour: css(colours[r.cls] || [0.9, 0.5, 0.1]), width: 1.2, dotted: ov.line_style === 'dotted' }));
        });
        (S.boundary || []).forEach(ring => lines.push({ points: ring, colour: css([0.95, 0.2, 0.2]), width: 1.5 }));
        return lines;
    }
    // Where the camera stands and the ground its view takes in: each corner of the view's sight
    // carried to the level of the point it looks at, or three spans out where it never reaches it.
    function minimapCamera(view, aspect) {
        const t = camera.target, distance = camera.distance, right = [view[0], view[4], view[8]], up = [view[1], view[5], view[9]], back = [view[2], view[6], view[10]];
        const eye = t.map((v, i) => v + back[i] * distance), half = Math.tan(camera.fov / 2);
        const [shiftX, shiftY] = camera.shift, footprint = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([sx, sy]) => {
            const dir = [0, 1, 2].map(i => -back[i] + right[i] * (sx - shiftX) * half * aspect + up[i] * (sy - shiftY) * half);
            let reach = 3 * span / Math.hypot(dir[0], dir[1], dir[2]);
            if (dir[2] < -1e-9) {
                const hit = (t[2] - eye[2]) / dir[2];
                if (hit > 0)
                    reach = Math.min(reach, hit);
            }
            return [eye[0] + dir[0] * reach + O[0], eye[1] + dir[1] * reach + O[1]];
        });
        return { eye: [eye[0] + O[0], eye[1] + O[1]], target: [t[0] + O[0], t[1] + O[1]], footprint };
    }
    // Slice: a vertical slab of chosen strike, position and thickness, or everything above an
    // elevation cut away. Every drawn, picked and measured fragment obeys it.
    let slicing = false, sliceMode = 'off', sliceAz = 0, sliceOffset = 0, sliceWidth = 100, sliceZ = Math.round(SZ), sliceCentre = null;
    function updateClip() { if (sliceMode === 'vertical') {
        if (!sliceCentre)
            sliceCentre = camera.target.slice(0, 2);
        clip = SceneTools.slab(sliceAz, sliceCentre, sliceOffset, sliceWidth);
    }
    else if (sliceMode === 'horizontal')
        clip = { mode: 2, z: sliceZ - O[2] };
    else
        clip = { mode: 0 }; }
    function renderSlice() {
        const box = document.getElementById('slice-panel');
        box.hidden = !slicing;
        document.getElementById('tool-slice').setAttribute('aria-pressed', String(slicing));
        if (!slicing)
            return;
        const reach = Math.max(100, Math.round(span)), top = Math.ceil(TER ? Math.max(TER.max, B.zmax) : B.zmax), bottom = Math.floor(B.zmin);
        const option = (value, label) => `<option value="${value}"${sliceMode === value ? ' selected' : ''}>${escapeHTML(say(label))}</option>`;
        box.innerHTML = `<label>${escapeHTML(say('Slice'))} <select id="slice-mode">${option('off', 'Off')}${option('vertical', 'Vertical section')}${option('horizontal', 'Horizontal cut')}</select></label>`
            + `<div ${sliceMode === 'vertical' ? '' : 'hidden'}><label>${escapeHTML(say('Azimuth'))} <input id="slice-az" type="range" min="0" max="179" step="1" value="${sliceAz}"><span>${sliceAz}°</span></label>`
            + `<label>${escapeHTML(say('Position'))} <input id="slice-pos" type="range" min="${-reach}" max="${reach}" step="${Math.max(1, Math.round(reach / 400))}" value="${sliceOffset}"><span>${sliceOffset} m</span></label>`
            + `<label>${escapeHTML(say('Thickness'))} <input id="slice-width" type="range" min="5" max="${Math.max(50, Math.round(reach / 2))}" step="5" value="${sliceWidth}"><span>${sliceWidth} m</span></label>`
            + `<button type="button" id="slice-centre">${escapeHTML(say('Through the view centre'))}</button> <button type="button" id="slice-face">${escapeHTML(say('Face the section'))}</button></div>`
            + `<div ${sliceMode === 'horizontal' ? '' : 'hidden'}><label>${escapeHTML(say('Elevation'))} <input id="slice-z" type="range" min="${bottom}" max="${top}" step="1" value="${sliceZ}"><span>${escapeHTML(say('RL'))} ${sliceZ} m</span></label></div>`;
        const live = (id, set, text) => { const input = document.getElementById(id); input.addEventListener('input', () => { set(+input.value); input.nextElementSibling.textContent = text(+input.value); updateClip(); draw(); }); };
        document.getElementById('slice-mode').addEventListener('change', e => { sliceMode = e.target.value; updateClip(); renderSlice(); draw(); });
        if (sliceMode === 'vertical') {
            live('slice-az', v => { sliceAz = v; }, v => `${v}°`);
            live('slice-pos', v => { sliceOffset = v; }, v => `${v} m`);
            live('slice-width', v => { sliceWidth = v; }, v => `${v} m`);
            document.getElementById('slice-centre').addEventListener('click', () => { sliceCentre = camera.target.slice(0, 2); sliceOffset = 0; updateClip(); renderSlice(); draw(); });
            document.getElementById('slice-face').addEventListener('click', () => { if (clip.mode === 1) {
                camera.orient(Math.atan2(clip.n[0], clip.n[1]), 1.5707);
                draw();
            } });
        }
        if (sliceMode === 'horizontal')
            live('slice-z', v => { sliceZ = v; }, v => `${say('RL')} ${v} m`);
        fillRanges(box);
        menuLists(box);
    }
    document.getElementById('tool-slice').addEventListener('click', () => { slicing = !slicing; if (!slicing) {
        sliceMode = 'off';
        updateClip();
    } renderSlice(); draw(); });
    // Measure: two clicks on anything drawn give the distance between them, its horizontal and
    // vertical parts, and its bearing and plunge.
    let measuring = false, measurePoints = [], measureLine = null, measureMessage = '', press = null;
    function updateMeasureLine() { if (measureLine) {
        if (!contextLost && measureLine.vb)
            gl.deleteBuffer(measureLine.vb);
        measureLine = null;
    } if (measurePoints.length === 2)
        measureLine = { vb: buf(new Float32Array([...measurePoints[0], ...measurePoints[1]])), count: 2 }; }
    function renderMeasure() {
        const box = document.getElementById('measure-panel');
        box.hidden = !measuring;
        document.getElementById('tool-measure').setAttribute('aria-pressed', String(measuring));
        if (!measuring)
            return;
        const row = (key, value) => `<dt>${escapeHTML(say(key))}</dt><dd>${escapeHTML(value)}</dd>`, point = (q) => `${letter('E')} ${(q[0] + O[0]).toFixed(1)}  ${letter('N')} ${(q[1] + O[1]).toFixed(1)}  ${say('RL')} ${(q[2] + O[2]).toFixed(1)}`;
        let html = `<b>${escapeHTML(say('Measure'))}</b> <button type="button" id="measure-clear">${escapeHTML(say('Clear'))}</button>`;
        html += `<div id="measure-prompt">${escapeHTML(measureMessage || say(measurePoints.length === 1 ? 'Click the second point.' : 'Click two points on the view.'))}</div>`;
        let rows = '';
        measurePoints.forEach((q, i) => { rows += row(i ? 'B' : 'A', point(q)); });
        if (measurePoints.length === 2) {
            const r = SceneTools.measure(measurePoints[0], measurePoints[1]);
            rows += row('Slope distance', `${r.slope.toFixed(1)} m`) + row('Horizontal distance', `${r.horizontal.toFixed(1)} m`) + row('Vertical difference', `${r.vertical >= 0 ? '+' : ''}${r.vertical.toFixed(1)} m`) + row('Azimuth', r.azimuth == null ? '—' : `${r.azimuth.toFixed(1)}°`) + row('Plunge', `${r.plunge.toFixed(1)}°`);
        }
        if (rows)
            html += `<dl id="measure-result">${rows}</dl>`;
        box.innerHTML = html;
        document.getElementById('measure-clear').addEventListener('click', () => { measurePoints = []; measureMessage = ''; updateMeasureLine(); renderMeasure(); draw(); });
    }
    function measureAt(x, y) {
        const q = pointAt(x, y);
        if (!q) {
            measureMessage = say('Nothing drawn under the cursor.');
            renderMeasure();
            return null;
        }
        if (measurePoints.length === 2)
            measurePoints = [];
        measurePoints.push(q);
        measureMessage = '';
        updateMeasureLine();
        renderMeasure();
        draw();
        return q;
    }
    canvas.addEventListener('pointerdown', e => { press = [e.clientX, e.clientY]; });
    canvas.addEventListener('click', e => { if (!measuring || !press || Math.hypot(e.clientX - press[0], e.clientY - press[1]) > 4)
        return; measureAt(e.clientX, e.clientY); });
    document.getElementById('tool-measure').addEventListener('click', () => { measuring = !measuring; if (!measuring) {
        measurePoints = [];
        measureMessage = '';
        updateMeasureLine();
    } renderMeasure(); draw(); });
    // A right-click (a right press released where it was pressed, since a right drag pans) or a long
    // press on a shell or surface opens a small menu to isolate it, or to show all while one is.
    const LONG_PRESS_MS = 550;
    const menu = document.getElementById('context-menu');
    let secondaryPress = null, longPress = null;
    function closeMenu() { menu.hidden = true; menu.replaceChildren(); }
    function openMenu(x, y) {
        if (!inspector || !currentMvp || contextLost)
            return;
        const entry = inspector.pick(x, y, key => key.startsWith('body:') || key.startsWith('beyond:') || key.startsWith('geology:')), items = entry ? isolationActions(entry.key) : isolated ? [{ label: 'Show all', run: showAll }] : [];
        closeMenu();
        if (!items.length)
            return;
        if (entry) {
            const [kind, index] = entry.key.split(':'), name = document.createElement('div');
            name.className = 'name';
            name.textContent = kind === 'body' ? shellName(S.bodies[+index]) : geoMeshes[+index].name;
            menu.append(name);
        }
        for (const item of items) {
            const button = document.createElement('button');
            button.type = 'button';
            button.setAttribute('role', 'menuitem');
            button.textContent = say(item.label);
            button.addEventListener('click', () => { closeMenu(); item.run(); });
            menu.append(button);
        }
        menu.style.left = `${Math.min(x, window.innerWidth - 200)}px`;
        menu.style.top = `${Math.min(y, window.innerHeight - 120)}px`;
        menu.hidden = false;
    }
    document.addEventListener('pointerdown', e => { if (!menu.contains(e.target))
        closeMenu(); });
    canvas.addEventListener('pointerdown', e => {
        if (e.button === 2)
            secondaryPress = [e.clientX, e.clientY];
        if (e.pointerType === 'touch' || e.pointerType === 'pen') {
            if (longPress)
                clearTimeout(longPress.timer);
            const x = e.clientX, y = e.clientY;
            longPress = { x, y, timer: setTimeout(() => { longPress = null; openMenu(x, y); }, LONG_PRESS_MS) };
        }
    });
    window.addEventListener('pointermove', e => { if (longPress && Math.hypot(e.clientX - longPress.x, e.clientY - longPress.y) > 8) {
        clearTimeout(longPress.timer);
        longPress = null;
    } });
    window.addEventListener('pointerup', e => {
        if (longPress) {
            clearTimeout(longPress.timer);
            longPress = null;
        }
        if (e.button === 2 && secondaryPress && Math.hypot(e.clientX - secondaryPress[0], e.clientY - secondaryPress[1]) <= 4)
            openMenu(e.clientX, e.clientY);
        if (e.button === 2)
            secondaryPress = null;
    });
    window.addEventListener('pointercancel', () => { if (longPress) {
        clearTimeout(longPress.timer);
        longPress = null;
    } secondaryPress = null; });
    // Snapshot: the view as drawn, with its labels, title, coordinate system, north arrow, scale bar
    // and the shells shown.
    document.getElementById('tool-snapshot').addEventListener('click', () => {
        draw();
        const shot = canvas.toDataURL('image/png'), image = new Image();
        image.onload = () => {
            const W = canvas.width, H = canvas.height, band = 54, out = document.createElement('canvas');
            out.width = W;
            out.height = H + band;
            const ctx = out.getContext('2d');
            // The title band in the toolbar's colours: Blueprint's dark gray 1 under its rule, the title in
            // the text's light gray and the facts beneath it in the secondary text's gray.
            const token = (name, fallback) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
            const text = token('--text', '#f6f7f9'), facts = token('--text-2', '#c5cbd3');
            ctx.fillStyle = token('--bp-dark-gray-1', '#1c2127');
            ctx.fillRect(0, 0, out.width, out.height);
            ctx.drawImage(image, 0, band);
            ctx.fillStyle = token('--edge', 'rgba(255,255,255,.2)');
            ctx.fillRect(0, band - 1, W, 1);
            const host = canvas.getBoundingClientRect();
            // Each label as the page writes it: its font and colour over a dark halo, at its opacity, a
            // deposit body's swatch before it.
            document.querySelectorAll('#labels div').forEach(el => {
                const r = el.getBoundingClientRect(), style = getComputedStyle(el), sx = W / host.width, sy = H / host.height;
                const swatch = el.classList.contains('deposit') ? style.getPropertyValue('--swatch').trim() : '', inset = swatch ? 12 : 0, x = (r.left + inset + (r.width - inset) / 2 - host.left) * sx, y = band + (r.top + r.height / 2 - host.top) * sy;
                ctx.save();
                ctx.globalAlpha = parseFloat(style.opacity) || 1;
                ctx.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
                ctx.textAlign = 'center';
                ctx.textBaseline = 'middle';
                if (swatch) {
                    ctx.fillStyle = swatch;
                    ctx.beginPath();
                    ctx.arc((r.left + 4 - host.left) * sx, y, 3.5, 0, 2 * Math.PI);
                    ctx.fill();
                }
                ctx.lineJoin = 'round';
                ctx.lineWidth = 3;
                ctx.strokeStyle = 'rgba(9,12,16,0.85)';
                ctx.strokeText(el.textContent, x, y);
                ctx.fillStyle = style.color;
                ctx.fillText(el.textContent, x, y);
                ctx.restore();
            });
            ctx.textAlign = 'left';
            ctx.textBaseline = 'alphabetic';
            ctx.fillStyle = text;
            const family = getComputedStyle(document.body).fontFamily;
            ctx.font = `600 16px ${family}`;
            ctx.fillText(say(S.title || S.project || ''), 12, 22);
            ctx.font = `12px ${family}`;
            ctx.fillStyle = facts;
            ctx.fillText(`${SceneTools.crsName(S)}${heights() ? ' · ' + heights() : ''} · ${say('VE')} ×${vexag.toFixed(1)} · ${new Date().toISOString().slice(0, 10)}`, 12, 42);
            ctx.fillStyle = text;
            const cx = W - 40, cy = band + 40;
            ctx.save();
            ctx.translate(cx, cy);
            ctx.rotate(compassAngle);
            ctx.beginPath();
            ctx.moveTo(0, -17);
            ctx.lineTo(6, 4);
            ctx.lineTo(0, 0);
            ctx.lineTo(-6, 4);
            ctx.closePath();
            ctx.fill();
            ctx.restore();
            ctx.textAlign = 'center';
            ctx.fillText(letter('N'), cx, cy + 30);
            if (scaleState) {
                const x0 = W - 20 - scaleState.px, y0 = out.height - 24;
                ctx.fillRect(x0, y0, scaleState.px, 4);
                ctx.textAlign = 'right';
                ctx.fillText(scaleState.label, W - 20, y0 - 6);
            }
            let y = band + 20;
            ctx.textAlign = 'left';
            meshes.forEach((m, i) => { if (!visible[i])
                return; const c = m.colour.map(v => Math.round(v * 255)); ctx.fillStyle = `rgb(${c[0]},${c[1]},${c[2]})`; ctx.fillRect(12, y - 9, 10, 10); if (m.stripes) {
                ctx.save();
                ctx.beginPath();
                ctx.rect(12, y - 9, 10, 10);
                ctx.clip();
                ctx.strokeStyle = `rgb(${Math.round(c[0] * 0.55)},${Math.round(c[1] * 0.55)},${Math.round(c[2] * 0.55)})`;
                for (let k = -8; k < 12; k += 4) {
                    ctx.beginPath();
                    ctx.moveTo(12 + k, y + 1);
                    ctx.lineTo(22 + k, y - 9);
                    ctx.stroke();
                }
                ctx.restore();
            } ctx.fillStyle = text; ctx.fillText(`${shellName(S.bodies[i])}${S.bodies[i].scope_area ? ' · ' + say(S.bodies[i].scope_area) : ''}`, 28, y); y += 16; });
            // The parts beyond the depth of investigation drawn, in one row: the first one's colour, dotted.
            const dotted = meshes.findIndex((_, i) => beyondShown(i));
            if (dotted >= 0) {
                const c = meshes[dotted].colour.map(v => Math.round(v * 255));
                ctx.fillStyle = `rgb(${c[0]},${c[1]},${c[2]})`;
                ctx.fillRect(12, y - 9, 10, 10);
                ctx.fillStyle = `rgb(${Math.round(c[0] * 0.55)},${Math.round(c[1] * 0.55)},${Math.round(c[2] * 0.55)})`;
                for (const [dx, dy] of [[2.5, 2.5], [7.5, 2.5], [2.5, 7.5], [7.5, 7.5]]) {
                    ctx.beginPath();
                    ctx.arc(12 + dx, y - 9 + dy, 1.3, 0, 2 * Math.PI);
                    ctx.fill();
                }
                ctx.fillStyle = text;
                ctx.fillText(say("Dotted, in its shell's colour: below the depth of investigation, not a body"), 28, y);
                y += 16;
            }
            const link = document.createElement('a');
            link.download = `${String(S.project || 'view').replace(/[^A-Za-z0-9]+/g, '_')}_3D_View_${new Date().toISOString().slice(0, 10)}.png`;
            link.href = out.toDataURL('image/png');
            link.click();
            toaster.show(say('Snapshot saved'), 'camera');
        };
        image.src = shot;
    });
    // The shells' parts, listed on request for the shells shown.
    function renderPartsTable() {
        const overview = document.getElementById('scene-overview');
        if (!overview)
            return;
        const shown = parts.map((p, i) => [p, i]).filter(([p]) => visible[p.body]);
        if (!tableOn || !shown.length) {
            overview.innerHTML = `<div class="note">${escapeHTML(say('Click a feature for its details. Esc returns to the overview.'))}</div>`;
            return;
        }
        const rows = shown.map(([p, i]) => {
            const c = p.colour.map(v => Math.round(v * 255)), q = p.p, test = targetsByPart[(S.bodies[p.body].stem || '') + '#' + q.part] || '';
            return `<tr data-i="${i}"${test ? ' class="tgt"' : ''}${selected === i ? ' class="sel"' : ''}><td class="l"><span class="sw" style="background:rgb(${c[0]},${c[1]},${c[2]})"></span>${escapeHTML(shellName(S.bodies[p.body]))} #${q.part}</td><td>${escapeHTML(test || '-')}</td>`
                + `<td>${vol(q.volume_m3)}${q.closed ? '' : '*'}</td><td>${fmt(q.strike_length_m)}</td><td>${fmt(q.across_strike_width_m)}</td><td>${fmt(q.vertical_extent_m)}</td>`
                + `<td>${fmt(q.depth_to_top_m)}</td><td>${fmt(q.depth_to_base_m)}${onFloor(q.depth_to_base_m) ? ' ' + escapeHTML(say('cut')) : ''}</td><td>${q.strike_azimuth_deg == null ? '-' : fmt(q.strike_azimuth_deg)}</td><td>${fmt(q.elongation, 1)}</td>`
                + `<td>${q.mean_inclination_deg == null ? '-' : fmt(q.mean_inclination_deg) + '/' + fmt(q.mean_declination_deg)}</td><td>${q.transverse_ratio == null ? '-' : fmt(q.transverse_ratio, 2)}</td>`
                + `<td>${fmt(q.centroid_easting_m)}</td><td>${fmt(q.centroid_northing_m)}</td></tr>`;
        }).join('');
        const head = ['Body / part', 'Test hole', 'Volume m3', 'Length m', 'Width m', 'Height m', 'Top m below ground', 'Base m below ground', 'Geometric axis deg', 'L:W', 'Mag dir', 'Transverse ratio', 'Easting', 'Northing'];
        overview.innerHTML = `<h2>${escapeHTML(say('Table of shell parts'))} (${shown.length})</h2><table><thead><tr>${head.map((h, k) => `<th${k ? '' : ' class="l"'}>${escapeHTML(say(h))}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table>`;
        if (ipOnly)
            overview.querySelectorAll('tr').forEach(tr => { [11, 10].forEach(k => tr.children[k].remove()); });
        overview.querySelectorAll('tbody tr').forEach(tr => tr.addEventListener('click', () => {
            const i = parseInt(tr.dataset.i, 10);
            selected = selected === i ? -1 : i;
            overview.querySelectorAll('tbody tr').forEach(o => o.classList.remove('sel'));
            if (selected >= 0)
                tr.classList.add('sel');
            draw();
            if (inspector)
                inspector.inspect(`part:${i}`);
        }));
    }
    window.addEventListener('keydown', e => {
        if (e.target.closest?.('input,select,textarea'))
            return;
        if (e.key === 'h' || e.key === 'H')
            panels.toggle();
        if (e.key === '?') {
            openShortcuts();
            e.preventDefault();
        }
        // Unlimited zoom makes it easy to end up nowhere; R comes back to the opening view.
        if (e.key === 'r' || e.key === 'R') {
            openingView();
            draw();
        }
        if (e.key === 'Escape' && measuring && measurePoints.length) {
            measurePoints = [];
            measureMessage = '';
            updateMeasureLine();
            renderMeasure();
            draw();
        }
        if (e.key === 'Escape') {
            closeMenu();
            showAll();
        }
    });
    function rebuildAll() { buildToolbar(); buildHud(); buildAbout(); buildShortcuts(); updateLegend(); renderPartsTable(); renderSlice(); renderMeasure(); renderIsolation(); closeMenu(); minimap?.relabel(); search?.relabel(); }
    // The action bar's panels (ScenePanels): the layer tree, the legend, the overview map and the
    // details. A feature picked opens its details; Back, Esc or a click on empty ground then returns
    // to the panel open before it, unless the reader opened the details from the bar or the table of
    // shell parts is shown there, which they return to instead.
    // The page draws its first frame once it has started, any state it restores applied, so a panel
    // opened while it starts draws nothing, which would decode the opening ground image before a
    // restored one replaces it.
    let detailsReturn = 'details', picking = false, started = false;
    const panels = ScenePanels.install({ bar: actionBar, dock, title: document.getElementById('dock-title'), close: document.getElementById('dock-close'),
        onChange: open => { if (open === 'details' && !picking)
            detailsReturn = 'details'; if (open === 'map')
            minimap?.redraw(); freeLeft(); if (started && !contextLost)
            draw(); } });
    if (!minimap)
        panels.offer('map', false);
    function openDetails() { if (panels.open !== 'details') {
        detailsReturn = panels.open;
        picking = true;
        panels.show('details');
        picking = false;
    } }
    function closeDetails() { if (panels.open === 'details' && detailsReturn !== 'details' && !tableOn)
        panels.show(detailsReturn); }
    window.addEventListener('resize', freeLeft);
    buildToolbar();
    buildHud();
    buildAbout();
    buildShortcuts();
    updateLegend();
    SceneI18n.onChange(() => { rebuildAll(); draw(); });
    SceneSite.install(window.location.href);
    // A clicked shell drawn in pieces opens the piece under the pointer: the point the shell alone
    // draws there (a revision no other pick has, so the depth picker renders it afresh; three.js's
    // ray against that shell alone) and the piece whose triangle is nearest it (SceneInspection.pieceAt).
    function pieceUnder(key, x, y) {
        const i = key.startsWith('body:') ? +key.slice(5) : -1, m = meshes[i], pieces = S.bodies[i]?.solid_pieces, source = m?.outlineSource;
        if (!pieces || !source || m.geometry !== 'ready')
            return null;
        const p = engineName === 'three' ? threePick(x, y, picked => picked === key)?.point ?? null : depthPicker.pick({ ...pickView(), revision: NaN, meshes: () => [m] }, x, y);
        const k = p && SceneInspection.pieceAt(surfaceVertices(source), meshFaces(source), pieces, [p[0] + O[0], p[1] + O[1], p[2] + O[2]]);
        return k == null ? null : `piece:${i}:${k}`;
    }
    inspector = SceneInspection.install({ canvas, gl: ownGL ? gl : null, scene: S, meshes, geoMeshes, holes, holeMesh, overlayBufs, parts, intervals: drillLogs.picks, narrow: pieceUnder, trenches: textured.filter(isTrench).map(m => ({ index: m.index, mesh: m, shown: () => !!texturedVisible[m.toggle] })),
        beyond: meshes.map((m, i) => ({ body: i, mesh: m.beyond, shown: () => beyondShown(i) })).filter(part => !!S.bodies[part.body].beyond_doi_basis),
        state: () => ({ mvp: currentMvp, vexag, revision: sceneRevision, gpuLocal: true, visible, geoVisible, showHoles, holeShown: holeAreaShown, overlayVisible, clip, drill: drillView, drillStyle,
            ghost: ghostKey }), sidebar: panel, active: () => !measuring, actions: isolationActions, onOpen: () => { inspecting = true; openDetails(); updateLegend(); if (engineName === 'three')
            draw(); }, onClose: () => { if (inspecting) {
            inspecting = false;
            closeDetails();
        } updateLegend(); if (engineName === 'three')
            draw(); },
        ...(engineName === 'three' ? { pick: (x, y, accept) => threePick(x, y, accept ?? (() => true))?.key ?? null } : {}) });
    // The pointer resting on a feature in the view (SceneHover) shows a card of its name, kind and
    // key values, read through the inspector's pick.
    const finite = (value) => typeof value === 'number' && Number.isFinite(value);
    const metres = (value) => finite(value) ? `${value.toLocaleString('en-US', { maximumFractionDigits: 1 })} m` : say('Unknown');
    // The tree's row actions show their tooltips as the toolbar's do.
    SceneToolbar.install(hud, document.getElementById('tooltip'));
    // What the reader's actions did, said in Blueprint's toasts (SceneToast): a link or a value
    // copied, a snapshot saved.
    const toaster = SceneToast.install({ host: document.getElementById('toasts'), closeLabel: () => say('Close') });
    // A copy button of the details copies its identifier or coordinate and says so; its tooltip is
    // the toolbar's.
    {
        const details = document.getElementById('feature-inspector');
        SceneToolbar.install(details, document.getElementById('tooltip'));
        details.addEventListener('click', event => {
            const button = event.target.closest?.('button[data-copy]');
            if (!button)
                return;
            const text = button.dataset.copy;
            SceneToast.copy(text).then(copied => toaster.show(copied ? format('Copied {0}', text) : say('It could not be copied: select it instead'), copied ? 'tick-circle' : 'info-sign'));
        });
    }
    // A feature's card: its id or name, its kind and one or two key values, in the page's language.
    function hoverCard(key) {
        const [kind, first, second] = key.split(':'), index = +first;
        if (kind === 'hole') {
            const o = holes[index], h = o.h, p = h.proposal, rows = [[say('Depth'), h.collar_only ? say('Never recorded') : metres(h.depth_m)]];
            if (p)
                rows.push([say('Class'), `${say(PROPOSED_CLASSES[proposedKey(p)])}${p.tier && p.tier !== 'target' ? ` · ${say(SceneInspection.TIER_TAGS[p.tier])}` : ''} · #${p.rank}`]);
            else if (layerArea(h))
                rows.push([say('Area'), say(layerArea(h))]);
            return { title: h.id, kind: say(HOLE_KINDS[o.kind] || 'Drill hole'), rows };
        }
        if (kind === 'body') {
            const bd = S.bodies[index], d = bd.deposit;
            // A deposit body's card holds the first two of its details' essentials: its leading deposit
            // model and barren ground, each with its relative weight.
            if (d)
                return { title: `#${d.rank} ${d.body}`, kind: say('Deposit-hypothesis body'),
                    rows: SceneInspection.depositEssentials(d).slice(0, 2).map(([label, value]) => [say(label), SceneInspection.value(value)]) };
            const rows = [];
            if (bd.scope)
                rows.push([say('Model'), scopeTitle(bd.scope, bd)]);
            if (finite(bd.depth_to_top_m))
                rows.push([say('Top depth'), metres(bd.depth_to_top_m)]);
            return { title: shellName(bd), kind: say(isCoincidence(index) ? 'Magnetic and chargeable coincidence' : 'Inversion body'), rows: rows.slice(0, 2) };
        }
        if (kind === 'trench') {
            const trench = S.textured[index].trench, p = trench.proposed, rows = [[say('Length'), metres(p ? p.length_m : trench.length_m)]];
            if (p)
                rows.push([say('Class'), p.trench_class ? say(SceneInspection.TRENCH_CLASSES[p.trench_class] ?? p.trench_class) : say(p.ground_kind === 'deposit body' ? SceneInspection.TIER_TAGS['deposit body'] : p.ground_kind)]);
            else
                rows.push([say('Depth'), SceneInspection.trenchDimension(trench.depth)]);
            return { title: trench.id, kind: say(trenchSubtitle(trench)), rows };
        }
        if (kind === 'overlay') {
            const ov = S.overlays[index], ring = (overlayRings[index] || [])[+second];
            if (!ring)
                return null;
            const role = labelRole(ov, ring);
            return { title: say(ring.label || ring.title || ov.name || 'Mapped feature'), kind: say(role === 'line' ? 'IP line' : ov.name || ov.title || 'Mapped feature'), rows: [] };
        }
        if (kind === 'geology')
            return { title: geoMeshes[index].name, kind: say('Geological surface'), rows: [] };
        return null;
    }
    SceneHover.install({ canvas, card: document.getElementById('hover-card'),
        describe: (x, y) => {
            if (!inspector || !currentMvp || contextLost)
                return null;
            const entry = inspector.pick(x, y);
            if (!entry)
                return null;
            const own = hoverCard(entry.key);
            if (own)
                return own;
            // A logged interval, a reading or a track: its details' title and first two rows.
            const details = entry.details();
            return { title: SceneInspection.value(details.title), kind: say(details.subtitle || ''), rows: details.rows.slice(0, 2).map(([label, value]) => [say(label), SceneInspection.value(value)]) };
        },
        open: (x, y) => { const top = document.elementFromPoint(x, y); return top === canvas || !!top?.closest('#labels'); } });
    // The search box (SceneSearch): every hole, trench, deposit body (by its id, which is the
    // inventory body it was drawn from, its run's target and its leading model), IP line and other
    // named feature of an outline layer, section and area the view holds, by id or name as recorded.
    const HOLE_KINDS = { proposed: 'Proposed drill hole', current: 'Current drill hole', historical: 'Historical drill hole' };
    const trenchSubtitle = (trench) => trench.proposed ? 'Proposed trench' : trench.historical ? 'Historical trench' : 'Dug trench';
    function searchItems() {
        const items = [], within = (area) => area ? { area } : {};
        (S.focus_areas || []).forEach((a, k) => items.push({ key: `area:${k}`, name: say(a.name), kind: 'Area', also: [a.name] }));
        holes.forEach((o, i) => items.push({ key: `hole:${i}`, name: o.h.id, kind: HOLE_KINDS[o.kind] || 'Drill hole', also: o.h.label && o.h.label !== o.h.id ? [o.h.label] : [], ...within(layerArea(o.h)) }));
        textured.forEach(m => {
            const record = S.textured[m.index];
            if (record.trench)
                items.push({ key: `trench:${m.index}`, name: record.trench.id, kind: trenchSubtitle(record.trench), ...within(m.area) });
            else if (!m.marker)
                items.push({ key: `section:${m.index}`, name: say(record.name), kind: 'Section', also: [record.name], ...within(m.area) });
        });
        S.bodies.forEach((bd, i) => { const d = bd.deposit; if (d)
            items.push({ key: `body:${i}`, name: d.body, kind: 'Deposit-hypothesis body', note: SceneInspection.depositLabel(d), also: [SceneInspection.depositLabel(d), d.target, ...(d.leading ? [say(d.leading.label)] : [])], ...within(layerArea(bd)) }); });
        (S.overlays || []).forEach((ov, oi) => {
            const rings = Array.isArray(ov.rings) ? ov.rings : overlayRings[oi];
            (rings || []).forEach((r, ri) => {
                const name = r.label || r.title;
                if (!name)
                    return;
                const role = labelRole(ov, r);
                if (role === 'area')
                    return;
                items.push({ key: `overlay:${oi}:${ri}`, name: say(name), kind: role === 'line' ? 'IP line' : ov.name || ov.title || 'Mapped feature', also: [name, ...(r.title && r.title !== name ? [r.title] : [])] });
            });
        });
        return items;
    }
    // Switches a layer of the tree on, through its tick as a click would, where it is off.
    function switchOn(selector) { const tick = hud.querySelector(selector); if (tick && !tick.checked) {
        tick.checked = true;
        tick.dispatchEvent(new Event('change'));
    } }
    // The points (world coordinates) a feature the search chose spans, once its layer is shown: a
    // shell's box only once its geometry is in.
    function featurePoints(key) {
        const [kind, first, second] = key.split(':'), index = +first;
        const onGround = (points) => points.map(([e, n]) => [e, n, GZ(e, n)]);
        if (kind === 'hole') {
            const o = holes[index];
            return o.path ? o.path.map(p => [p[0], p[1], p[2]]) : [[o.h.e, o.h.n, o.h.z]];
        }
        if (kind === 'trench') {
            const trench = S.textured[index].trench;
            return onGround(trench.line || trench.footprint?.line || [trench.start, trench.end]);
        }
        if (kind === 'section') {
            const box = S.textured[index].extent_m;
            return box && box.length === 6 ? [[box[0], box[1], box[2]], [box[3], box[4], box[5]]] : null;
        }
        if (kind === 'body') {
            const b = meshes[index].bounds;
            return b ? [[b[0], b[1], b[2]], [b[3], b[4], b[5]]] : null;
        }
        if (kind === 'overlay') {
            const rings = overlayRings[index] || (Array.isArray(S.overlays[index].rings) ? S.overlays[index].rings : null), ring = rings?.[+second];
            return ring ? onGround(ring.pts) : null;
        }
        return null;
    }
    // A feature too small to frame on its own (a hole, a short trench) is framed with the ground
    // FEATURE_FRAME_M across around it.
    const FEATURE_FRAME_M = 120;
    function frameFeature(points) {
        const lo = [0, 1, 2].map(k => Math.min(...points.map(p => p[k]))), hi = [0, 1, 2].map(k => Math.max(...points.map(p => p[k])));
        for (const k of [0, 1])
            if (hi[k] - lo[k] < FEATURE_FRAME_M) {
                const middle = (lo[k] + hi[k]) / 2;
                lo[k] = middle - FEATURE_FRAME_M / 2;
                hi[k] = middle + FEATURE_FRAME_M / 2;
            }
        const corners = [];
        for (const e of [lo[0], hi[0]])
            for (const n of [lo[1], hi[1]])
                for (const z of [lo[2], hi[2]])
                    corners.push(displayed(e, n, z));
        camera.fit([{ points: corners, fill: OPENING_FILL }], canvas.clientWidth / Math.max(1, canvas.clientHeight), openArea());
        draw();
    }
    // A choice shows the feature's layer where it is off, opens its details where it has them (so
    // the view frames it beside the details), and frames it; a shell whose geometry is still in its
    // file beside the page is framed once it is in.
    function goToFeature(item) {
        const [kind, first] = item.key.split(':'), index = +first;
        if (kind === 'area') {
            const go = document.getElementById('goto');
            go.value = first;
            go.dispatchEvent(new Event('change'));
            return;
        }
        if (kind === 'hole') {
            const o = holes[index], area = layerArea(o.h);
            if (!showHoles)
                switchOn('#hol');
            if (!holeAreaShown(index))
                switchOn(o.kind === 'proposed' ? `input[data-proposed="${CSS.escape(area)}"]` : `input[data-holes="${CSS.escape(area)}"]`);
        }
        if (kind === 'trench' || kind === 'section')
            switchOn(`input[data-tx="${CSS.escape(textured[index].toggle)}"]`);
        if (kind === 'body')
            switchOn(`input[data-i="${index}"]`);
        if (kind === 'overlay')
            switchOn(`input[data-ov="${index}"]`);
        if (inspector && kind !== 'section')
            inspector.inspect(item.key);
        let tries = 0;
        const frame = () => { const points = featurePoints(item.key); if (points && points.length)
            frameFeature(points);
        else if (tries++ < 100)
            setTimeout(frame, 50); };
        frame();
    }
    const search = localHole ? null : SceneSearch.install({ input: document.getElementById('search'), list: document.getElementById('search-results'), items: searchItems, choose: goToFeature });
    renderPartsTable();
    // The page opens with the layer tree shown beside the bar, its groups folded.
    panels.show('layers');
    openingView();
    // A recorded turn, pan or zoom is replayed with the numbers and points it was made with.
    const replayable = (args) => Array.isArray(args) && args.every(arg => arg === null || Number.isFinite(arg) || (Array.isArray(arg) && arg.length === 3 && arg.every(Number.isFinite)));
    for (const [method, args] of restoredState?.cameraActions || [])
        if (['rotate', 'pan', 'zoom'].includes(method) && replayable(args))
            camera[method](...args);
    if (restoredState) {
        applyingRestoredState = true;
        for (const item of restoredState.controls || []) {
            const control = document.querySelector(item.selector);
            if (!control)
                continue;
            if (control.type === 'checkbox')
                control.checked = !!item.checked;
            else
                control.value = item.value;
            control.dispatchEvent(new Event(control.type === 'range' ? 'input' : 'change'));
        }
        if (Number.isInteger(restoredState.selected) && restoredState.selected >= 0 && restoredState.selected < parts.length) {
            selected = restoredState.selected;
            panel.querySelector(`tbody tr[data-i="${selected}"]`)?.classList.add('sel');
        }
        if (restoredState.panel !== undefined)
            panels.show(typeof restoredState.panel === 'string' ? restoredState.panel : null);
        applyingRestoredState = false;
    }
    // A link to the view (SceneLink): the address records the camera, the vertical exaggeration,
    // the language, the panel open, the ground image and its opacity and the layers shown, each
    // layer by a tag of what it is and only where it differs from how the page opens.
    function bodyLinkKey(bd) { return ['b', bd.deposit ? `${bd.deposit.run} ${bd.deposit.target}` : '', bd.scope || '', bd.quantity || '', String(bd.level ?? ''), bd.level_kind || '', String(bd.percentile ?? ''), bd.name].join('|'); }
    function linkLayers() {
        const out = [], add = (key, tick, shown) => out.push({ tag: SceneLink.tag(key), tick, shown });
        S.bodies.forEach((bd, i) => { if (certaintyOf[i] < 0)
            add(bodyLinkKey(bd), `input[data-i="${i}"]`, isOn(i)); });
        geoMeshes.forEach((m, i) => add(`g|${m.name}`, `input[data-g="${i}"]`, !!geoVisible[i]));
        Object.keys(texturedToggles).forEach(t => add(`t|${t}`, `input[data-tx="${CSS.escape(t)}"]`, !!texturedVisible[t]));
        (S.overlays || []).forEach((ov, oi) => add(`o|${ov.name || ov.title || ''}|${layerArea(ov)}`, `input[data-ov="${oi}"]`, !!overlayVisible[oi]));
        if (AREAS.length)
            Object.keys(holeAreaOn).forEach(area => add(`h|${area}`, `input[data-holes="${CSS.escape(area)}"]`, holeAreaOn[area] !== false));
        else
            add('holes', '#hol', showHoles);
        Object.keys(proposedAreaOn).forEach(area => add(`p|${area}`, `input[data-proposed="${CSS.escape(area)}"]`, proposedAreaOn[area] !== false));
        add('boundary', '#bnd', showBoundary);
        return out;
    }
    const drapeTag = (i) => { const sd = S.surfaces[i]; return SceneLink.tag(`d|${sd.name}|${sd.group || ''}|${layerArea(sd)}`); };
    const openedLayers = new Map(linkLayers().map(layer => [layer.tag, layer.shown])), openedDrape = surfaceIndex;
    function linkState() {
        const t = camera.target, on = new Set(), off = new Set();
        const state = { pose: { pivot: [t[0] + O[0], t[1] + O[1], t[2] / vexag + O[2]], yaw: camera.yaw, pitch: camera.pitch, distance: camera.distance, shift: camera.shift }, language: SceneI18n.language, panel: panels.open, on: [], off: [] };
        if (vexag !== 1)
            state.vexag = vexag;
        if (groundOpacity !== 1)
            state.opacity = groundOpacity;
        if (surfaceIndex !== openedDrape)
            state.drape = surfaceIndex < 0 ? 'none' : drapeTag(surfaceIndex);
        for (const layer of linkLayers()) {
            const opened = openedLayers.get(layer.tag);
            if (layer.shown && opened === false)
                on.add(layer.tag);
            else if (!layer.shown && opened === true)
                off.add(layer.tag);
        }
        state.on = [...on];
        state.off = [...off];
        return state;
    }
    function placeCamera(pose) { camera.place({ target: displayed(pose.pivot[0], pose.pivot[1], pose.pivot[2]), yaw: pose.yaw, pitch: pose.pitch, distance: pose.distance, shift: pose.shift }); }
    // The view a link records, each layer switched through its own tick as a click would; what the
    // link leaves out (the exaggeration, the ground image, a layer) is as the page opens.
    function applyLink(state) {
        applyingRestoredState = true;
        try {
            if (state.language && state.language !== SceneI18n.language)
                SceneI18n.set(state.language);
            const slide = (input, value) => { if (input && +input.value !== value) {
                input.value = String(value);
                input.dispatchEvent(new Event('input'));
            } };
            slide(document.getElementById('vex'), state.vexag ?? 1);
            const on = new Set(state.on), off = new Set(state.off);
            for (const layer of linkLayers()) {
                const want = on.has(layer.tag) ? true : off.has(layer.tag) ? false : openedLayers.get(layer.tag) ?? layer.shown;
                if (want === layer.shown)
                    continue;
                const tick = hud.querySelector(layer.tick);
                if (tick) {
                    tick.checked = want;
                    tick.dispatchEvent(new Event('change'));
                }
            }
            const drape = state.drape === undefined ? openedDrape : state.drape === 'none' ? -1 : (S.surfaces || []).findIndex((_, i) => drapeTag(i) === state.drape);
            if (drape !== surfaceIndex && (drape >= 0 || state.drape === 'none' || state.drape === undefined)) {
                surfaceIndex = drape;
                syncDrapeLists();
            }
            slide(hud.querySelector('input[data-alpha]'), state.opacity ?? 1);
            if (state.panel !== undefined)
                panels.show(state.panel);
        }
        finally {
            applyingRestoredState = false;
        }
        updateLegend();
        if (state.pose)
            placeCamera(state.pose);
    }
    const link = SceneLink.install({ read: linkState, apply: state => { applyLink(state); draw(); }, button: document.getElementById('copy-link'), copy: SceneToast.copy,
        notify: (text, copied) => toaster.show(text, copied ? 'tick-circle' : 'info-sign'), say });
    // A page reloaded after a lost graphics context restores its own controls; the link then gives
    // the camera as it last was.
    const linked = link.read();
    if (linked && restoredState) {
        if (linked.pose)
            placeCamera(linked.pose);
    }
    else if (linked)
        applyLink(linked);
    linkChanged = link.changed;
    started = true;
    // A lost context stops the drawing under either engine; once restored, the page is opened again
    // with its controls, camera and panel as they were.
    canvas.addEventListener('webglcontextlost', event => { event.preventDefault(); contextLost = true; textureGeneration++; surfaces.forEach((_, index) => releaseSurfaceTexture(index)); (S.overlays || []).forEach((_, index) => releaseOverlay(index)); requestedSurfaceIndex = -1; const warning = document.getElementById('warn'); warning.hidden = false; warning.textContent = say('The graphics context was lost. The view will recover when the device is available.'); });
    canvas.addEventListener('webglcontextrestored', () => {
        // Shaders, picking targets and mesh buffers are invalid too. A fresh document
        // rebuilds all GPU objects and event handlers from the unchanged shared payload.
        const controls = Array.from(hud.querySelectorAll('input,select')).map(control => ({ selector: tickSelector(control), value: control.value, checked: control.checked })).filter(item => item.selector);
        controls.sort((a, b) => +b.selector.startsWith('#drape') - +a.selector.startsWith('#drape'));
        try {
            sessionStorage.setItem(restoreKey, JSON.stringify({ run_id: S.run_id, project: S.project, controls, cameraActions, selected, panel: panels.open }));
        }
        catch { }
        window.location.reload();
    });
    window.addEventListener('resize', draw);
    draw();
    SceneLoading.ready();
})();
