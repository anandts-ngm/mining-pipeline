// scene_occlusion.js is generated from scene_occlusion.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* Ambient occlusion and silhouette lines on the solid bodies, worked out from their depth once the
   solid bodies are drawn and before anything else is (scene_page draw): a fold, a hollow or the
   foot of one body against another is darkened by how much of the sky the solids around it hide,
   and each solid's outline against what lies behind it is drawn in a thin dark line. It is what
   gives a matte surface its shape without a highlight, as ParaView's and Leapfrog Geo's solids
   are drawn. Everything here is presentation: it changes how dark a pixel of a solid is, never
   where a surface is or which colour it carries, and a face open to the sky (no solid within the
   occlusion's reach in front of it) and away from an outline keeps its colour exactly, so a face
   lit head-on still shows its legend colour (tests/test_scene_lighting.py).

   The occlusion reads a depth of its own, of the solids drawn again at half resolution, and not
   the frame's: the page draws each body a few steps of the depth buffer back by its rank, so that
   coincident faces of nested shells show in a fixed order (scene_page behind), and a step scaled
   by each triangle's slope differs from triangle to triangle of one surface, which the occlusion
   would read as folds and darken in blotches. The outlines and the upsampling's weights read the
   frame's depth, which those steps do not move by more than they allow.

   The method is Scalable Ambient Obscurance (McGuire, Mara and Luebke, HPG 2012), the estimator
   of the Alchemy algorithm (McGuire et al., HPG 2011) taken on a spiral of taps about each pixel,
   turned by a different angle at every pixel so that the few taps of neighbouring pixels cover the
   disc between them, then smoothed by a separable blur that keeps to one surface (a bilateral
   filter on depth), as SAO does. It is computed at half the frame's resolution, the cost growing
   with the pixels drawn, and brought back to every pixel by joint bilateral upsampling (Kopf et
   al., SIGGRAPH 2007): the four nearest half-resolution values, each weighed by how near its depth
   lies to the pixel's own, so that a body's occlusion does not bleed onto the one behind it. A
   pixel's normal is rebuilt from the depth of its neighbours, taking on each axis the neighbour
   nearer in depth, so the normal at a body's edge is that of its own face. */
const SceneOcclusion = (() => {
    // Taps per pixel and the turns of the spiral they lie on (SAO's table pairs 12 taps with an
    // odd number of turns, so no two taps line up).
    const TAPS = 12, TURNS = 7;
    // The occlusion's reach in the world, as a share of the camera's distance from the point it
    // turns about: 5 % of it, 50 m with the camera 1 km away. A fixed reach in metres would darken
    // a licence-wide view into a smudge and miss the folds of a body seen close; a share keeps the
    // same share of the picture. It is wide enough that the occlusion follows a body's folds and
    // not each step of its contouring on the model's cells (the stair BIAS ignores).
    const REACH_SHARE = 0.05;
    // No tap is taken farther than this many pixels from its pixel: a reach drawn wider than that
    // (a body seen very close) reads texels far apart, which is slow, for no change in the picture.
    const MAX_REACH_PX = 96;
    // SAO's estimator: a tap occludes by how far it stands above the pixel's face, less BIAS (as
    // a share of the reach), so neither the rounding of a flat face's depth nor the shallow steps
    // of a contoured surface darken it; EPSILON keeps a tap on the pixel's own point from dividing
    // by nought, and STRENGTH scales the sum. The occlusion is then mixed into the light at SHARE,
    // so the deepest fold keeps 1 - SHARE of its light and a body's colour stays readable in it.
    const BIAS = 0.12, EPSILON = 0.01, STRENGTH = 1.6, SHARE = 0.7;
    // The blur and the upsampling weigh a neighbour by how near its depth lies to the pixel's own:
    // nought once the two differ by 1 / DEPTH_SHARPNESS of their distance from the eye (4 %).
    const DEPTH_SHARPNESS = 25;
    // A solid's pixel is on its outline where a neighbouring pixel shows no solid, or a solid
    // farther from the eye by more than EDGE_PX times the width a pixel covers at that distance (a
    // step a face seen even at a steep slant does not make). It is darkened by EDGE_DARKNESS, half
    // that where only one of its four neighbours lies beyond, so the line is about a pixel wide.
    const EDGE_PX = 16, EDGE_DARKNESS = 0.5;
    const number = (value) => value.toFixed(6);
    const HEADER = `#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
uniform vec2 clip;uniform vec4 lens;uniform float span;
float viewZ(float d){return 2.*clip.x*clip.y/(clip.y+clip.x-(2.*d-1.)*(clip.y-clip.x));}
vec3 viewAt(vec2 t,float d){vec2 c=t*2.-1.;float z=viewZ(d);return vec3((c.x+lens.z)*z*lens.x,(c.y+lens.w)*z*lens.y,-z);}
vec2 packKey(float k){k=clamp(k,0.,1.);float h=floor(k*256.);return vec2(h/256.,k*256.-h);}
float unpackKey(vec2 p){return p.x*(256./257.)+p.y*(1./257.);}
float keyOf(float z){return log(max(z,clip.x)/clip.x)/span;}
float near(float a,float b){return max(0.,1.-abs(a-b)*span*${number(DEPTH_SHARPNESS)});}
`;
    // The occlusion at half resolution, from the solids' depth at half resolution (``low``
    // pixels), its taps ``r`` pixels of the full frame away: (occlusion, depth key in two bytes,
    // 1 on a solid).
    const OCCLUSION = `${HEADER}uniform sampler2D depth;uniform vec2 full;uniform vec2 low;uniform float reach;uniform float scale;
void main(){vec2 uv=gl_FragCoord.xy/low;float d=texture2D(depth,uv).r;if(d>=1.){gl_FragColor=vec4(1.,0.,0.,0.);return;}
 vec3 c=viewAt(uv,d);vec2 px=1./low;
 float dl=texture2D(depth,uv-vec2(px.x,0.)).r,dr=texture2D(depth,uv+vec2(px.x,0.)).r,dd=texture2D(depth,uv-vec2(0.,px.y)).r,du=texture2D(depth,uv+vec2(0.,px.y)).r;
 vec3 ex=abs(dl-d)<abs(dr-d)?c-viewAt(uv-vec2(px.x,0.),dl):viewAt(uv+vec2(px.x,0.),dr)-c;
 vec3 ey=abs(dd-d)<abs(du-d)?c-viewAt(uv-vec2(0.,px.y),dd):viewAt(uv+vec2(0.,px.y),du)-c;
 vec3 n=normalize(cross(ex,ey));if(dot(n,c)>0.)n=-n;
 float z=-c.z,r=min(scale*reach/z,${number(MAX_REACH_PX)}),sum=0.;
 if(r>=2.){float turn=6.2831853*fract(52.9829189*fract(dot(gl_FragCoord.xy,vec2(0.06711056,0.00583715))));
  for(int i=0;i<${TAPS};i++){float a=(float(i)+.5)/${TAPS}.,angle=a*${number(TURNS * 2 * Math.PI)}+turn;
   vec2 t=uv+a*r*vec2(cos(angle),sin(angle))/full;if(t.x<0.||t.y<0.||t.x>1.||t.y>1.)continue;
   float dq=texture2D(depth,t).r;if(dq>=1.)continue;
   vec3 v=(viewAt(t,dq)-c)/reach;float vv=dot(v,v),f=max(1.-vv,0.);
   sum+=f*f*f*max((dot(v,n)-${number(BIAS)})/(${number(EPSILON)}+vv),0.);}}
 gl_FragColor=vec4(max(0.,1.-${number(STRENGTH * 5 / TAPS)}*sum),packKey(keyOf(z)),1.);}`;
    // The separable blur on one surface (along ``axis``), SAO's Gaussian of nine taps.
    const BLUR = `${HEADER}uniform sampler2D source;uniform vec2 axis;uniform vec2 size;
void main(){vec2 uv=gl_FragCoord.xy/size;vec4 c=texture2D(source,uv);if(c.a<.5){gl_FragColor=c;return;}
 float key=unpackKey(c.gb),sum=c.r*.153170,total=.153170;
 for(int k=-4;k<=4;k++){if(k==0)continue;vec4 s=texture2D(source,uv+axis*float(k)/size);if(s.a<.5)continue;
  float w=(k==1||k==-1?.144893:k==2||k==-2?.122649:k==3||k==-3?.092902:.062970)*near(unpackKey(s.gb),key);sum+=s.r*w;total+=w;}
 gl_FragColor=vec4(sum/total,c.gba);}`;
    // A pixel's occlusion brought up from the half-resolution ``occlusion`` (``low`` pixels): the
    // four nearest values, each weighed by how near its depth key lies to the pixel's ``key``
    // (over the depth ``span`` of the frame). The three.js engine's solids read it too
    // (scene_three).
    const UPSAMPLE = `float occlusionAt(sampler2D occlusion,vec2 low,float key,float span){vec2 h=gl_FragCoord.xy*.5-.5,i=floor(h),f=h-i;float sum=0.,total=0.;
 for(int k=0;k<4;k++){vec2 o=vec2(mod(float(k),2.),floor(float(k)/2.));vec4 s=texture2D(occlusion,(i+o+.5)/low);
  float w=(o.x>.5?f.x:1.-f.x)*(o.y>.5?f.y:1.-f.y)*(s.a<.5?0.:max(max(0.,1.-abs(s.g*(256./257.)+s.b*(1./257.)-key)*span*${number(DEPTH_SHARPNESS)}),.001));sum+=s.r*w;total+=w;}
 return total>0.?sum/total:1.;}
`;
    // Every pixel of a solid: its occlusion brought up from half resolution and its outline,
    // written as the factor its colour is multiplied by (the blend), in sRGB, since the frame holds
    // sRGB and the occlusion darkens linear light.
    const COMPOSE = `${HEADER}${UPSAMPLE}uniform sampler2D depth;uniform sampler2D occlusion;uniform vec2 full;uniform vec2 low;uniform float scale;
void main(){vec2 uv=gl_FragCoord.xy/full;float d=texture2D(depth,uv).r;if(d>=1.)discard;
 float z=viewZ(d),key=keyOf(z),ao=occlusionAt(occlusion,low,key,span);
 float gap=${number(EDGE_PX)}*z/scale,edge=0.;vec2 px=1./full;
 for(int k=0;k<4;k++){vec2 o=k==0?vec2(px.x,0.):k==1?vec2(-px.x,0.):k==2?vec2(0.,px.y):vec2(0.,-px.y);float dn=texture2D(depth,uv+o).r;
  if(dn>=1.||viewZ(dn)-z>gap)edge+=.5;}
 float light=mix(1.,ao,${number(SHARE)})*(1.-${number(EDGE_DARKNESS)}*min(edge,1.));
 gl_FragColor=vec4(vec3(pow(light,1./2.2)),1.);}`;
    function create(gl, frame) {
        function shader(type, source) {
            const item = gl.createShader(type);
            gl.shaderSource(item, source);
            gl.compileShader(item);
            if (!gl.getShaderParameter(item, gl.COMPILE_STATUS))
                throw Error(gl.getShaderInfoLog(item));
            return item;
        }
        const vertex = 'attribute vec2 p;void main(){gl_Position=vec4(p,0.,1.);}';
        function program(source) {
            const item = gl.createProgram();
            gl.attachShader(item, shader(gl.VERTEX_SHADER, vertex));
            gl.attachShader(item, shader(gl.FRAGMENT_SHADER, source));
            gl.linkProgram(item);
            if (!gl.getProgramParameter(item, gl.LINK_STATUS))
                throw Error(gl.getProgramInfoLog(item));
            const at = (name) => gl.getUniformLocation(item, name);
            return { item, at, p: gl.getAttribLocation(item, 'p') };
        }
        const passes = { occlusion: program(OCCLUSION), blur: program(BLUR), compose: program(COMPOSE) };
        const depthTextures = gl.getExtension('WEBGL_depth_texture');
        const quad = gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER, quad);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
        // Two half-resolution targets the blur passes between, and the solids' depth at half
        // resolution with a colour target of its own (WebGL 1 promises no framebuffer of depth
        // alone); ``ready`` is false where the device cannot draw into that depth.
        let targets = [], halfW = 0, halfH = 0;
        let solids = null, ready = false;
        const texture = (w, h, format, type) => {
            const item = gl.createTexture();
            gl.bindTexture(gl.TEXTURE_2D, item);
            for (const [name, value] of [[gl.TEXTURE_MIN_FILTER, gl.NEAREST], [gl.TEXTURE_MAG_FILTER, gl.NEAREST], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]])
                gl.texParameteri(gl.TEXTURE_2D, name, value);
            gl.texImage2D(gl.TEXTURE_2D, 0, format, w, h, 0, format, type, null);
            return item;
        };
        function allocate(w, h) {
            targets.forEach(t => { gl.deleteTexture(t.texture); gl.deleteFramebuffer(t.framebuffer); });
            if (solids) {
                gl.deleteTexture(solids.colour);
                gl.deleteTexture(solids.depth);
                gl.deleteFramebuffer(solids.framebuffer);
            }
            halfW = w;
            halfH = h;
            targets = [0, 1].map(() => {
                const colour = texture(w, h, gl.RGBA, gl.UNSIGNED_BYTE);
                const framebuffer = gl.createFramebuffer();
                gl.bindFramebuffer(gl.FRAMEBUFFER, framebuffer);
                gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, colour, 0);
                return { texture: colour, framebuffer };
            });
            solids = { colour: texture(w, h, gl.RGBA, gl.UNSIGNED_BYTE), depth: texture(w, h, gl.DEPTH_COMPONENT, gl.UNSIGNED_INT), framebuffer: gl.createFramebuffer() };
            gl.bindFramebuffer(gl.FRAMEBUFFER, solids.framebuffer);
            gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, solids.colour, 0);
            gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, solids.depth, 0);
            ready = gl.checkFramebufferStatus(gl.FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE;
            gl.bindTexture(gl.TEXTURE_2D, null);
        }
        function run(pass, textures, uniforms) {
            gl.useProgram(pass.item);
            gl.bindBuffer(gl.ARRAY_BUFFER, quad);
            gl.enableVertexAttribArray(pass.p);
            gl.vertexAttribPointer(pass.p, 2, gl.FLOAT, false, 0, 0);
            textures.forEach((texture, unit) => { gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D, texture); });
            uniforms(pass);
            gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
            // A texture left bound would make a later draw into a framebuffer holding it fail.
            textures.forEach((_, unit) => { gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D, null); });
            gl.activeTexture(gl.TEXTURE0);
        }
        /** Darkens the solids drawn so far in the frame. ``view`` is the frame's projection (with
            its lens shift), its near and far planes, the camera's distance from the point it turns
            about and the frame's size in pixels; ``drawSolids`` draws those solids again with the
            caller's program, its uniforms as the frame set them, into the depth bound. The caller's
            program, tests, blending and depth mask are as they were after; vertex attributes are
            left off and the viewport is the frame's. */
        function apply(view, drawSolids) {
            const depth = frame.depth;
            if (!depth || !depthTextures)
                return;
            const w = view.width, h = view.height, hw = Math.max(1, Math.ceil(w / 2)), hh = Math.max(1, Math.ceil(h / 2));
            if (hw !== halfW || hh !== halfH)
                allocate(hw, hh);
            if (!ready || !solids) {
                frame.bindFrame();
                return;
            }
            const previous = gl.getParameter(gl.CURRENT_PROGRAM), depthMask = gl.getParameter(gl.DEPTH_WRITEMASK);
            const switches = [gl.STENCIL_TEST, gl.DEPTH_TEST, gl.BLEND, gl.POLYGON_OFFSET_FILL].map(cap => [cap, gl.isEnabled(cap)]);
            const blend = [gl.BLEND_SRC_RGB, gl.BLEND_DST_RGB, gl.BLEND_SRC_ALPHA, gl.BLEND_DST_ALPHA].map(name => gl.getParameter(name));
            switches.forEach(([cap]) => gl.disable(cap));
            gl.bindFramebuffer(gl.FRAMEBUFFER, solids.framebuffer);
            gl.viewport(0, 0, hw, hh);
            gl.enable(gl.DEPTH_TEST);
            gl.depthMask(true);
            gl.colorMask(false, false, false, false);
            gl.clearDepth(1);
            gl.clear(gl.DEPTH_BUFFER_BIT);
            drawSolids();
            gl.colorMask(true, true, true, true);
            gl.disable(gl.DEPTH_TEST);
            gl.depthMask(false);
            for (let i = 0; i < gl.getParameter(gl.MAX_VERTEX_ATTRIBS); i++)
                gl.disableVertexAttribArray(i);
            const p = view.proj, span = Math.log(view.far / view.near);
            // Pixels per metre at a metre from the eye, across the full frame's height.
            const scale = 0.5 * h * p[5];
            const common = (pass) => {
                gl.uniform2f(pass.at('clip'), view.near, view.far);
                gl.uniform1f(pass.at('span'), span);
                gl.uniform4f(pass.at('lens'), 1 / p[0], 1 / p[5], p[8], p[9]);
            };
            gl.bindFramebuffer(gl.FRAMEBUFFER, targets[0].framebuffer);
            gl.viewport(0, 0, hw, hh);
            run(passes.occlusion, [solids.depth], pass => {
                common(pass);
                gl.uniform1i(pass.at('depth'), 0);
                gl.uniform2f(pass.at('full'), w, h);
                gl.uniform2f(pass.at('low'), hw, hh);
                gl.uniform1f(pass.at('reach'), REACH_SHARE * view.distance);
                gl.uniform1f(pass.at('scale'), scale);
            });
            for (const [from, to, step] of [[0, 1, [1, 0]], [1, 0, [0, 1]]]) {
                gl.bindFramebuffer(gl.FRAMEBUFFER, targets[to].framebuffer);
                run(passes.blur, [targets[from].texture], pass => {
                    common(pass);
                    gl.uniform1i(pass.at('source'), 0);
                    gl.uniform2f(pass.at('axis'), step[0], step[1]);
                    gl.uniform2f(pass.at('size'), hw, hh);
                });
            }
            frame.withoutDepth(() => {
                gl.viewport(0, 0, w, h);
                gl.enable(gl.BLEND);
                gl.blendFunc(gl.DST_COLOR, gl.ZERO);
                run(passes.compose, [depth, targets[0].texture], pass => {
                    common(pass);
                    gl.uniform1i(pass.at('depth'), 0);
                    gl.uniform1i(pass.at('occlusion'), 1);
                    gl.uniform2f(pass.at('full'), w, h);
                    gl.uniform2f(pass.at('low'), hw, hh);
                    gl.uniform1f(pass.at('scale'), scale);
                });
                gl.disable(gl.BLEND);
            });
            frame.bindFrame();
            gl.disableVertexAttribArray(passes.compose.p);
            gl.blendFuncSeparate(blend[0], blend[1], blend[2], blend[3]);
            switches.forEach(([cap, on]) => { if (on)
                gl.enable(cap);
            else
                gl.disable(cap); });
            gl.depthMask(depthMask);
            gl.useProgram(previous);
        }
        return { apply };
    }
    return { create, OCCLUSION, BLUR, UPSAMPLE, SHARE, REACH_SHARE };
})();
