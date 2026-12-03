// scene_transparency.js is generated from scene_transparency.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* Weighted blended transparency: McGuire & Bavoil, JCGT 2(2), 2013.
   Accumulation and revealage share opaque depth; intersecting shells need no triangle sort.

   The frame is drawn off the screen, into a colour texture that shares its depth and stencil
   with the two transparency targets, and presented at the end of the frame. Where the device
   lets a depth and stencil buffer be a texture (WEBGL_depth_texture), the frame's depth can be
   read by a later pass: the ambient occlusion of the solid bodies (SceneOcclusion). */
const SceneTransparency = (() => {
    // A frame drawn off the screen takes none of the canvas's multisampling (WebGL 1 has no
    // multisampled render targets), so every edge in it is stair-stepped, the bodies' silhouettes
    // most of all. Once the solid bodies are drawn and shaded, and before any line, label, hole,
    // section or the ground is, the frame is smoothed in place (``antialias``) by FXAA (Lottes,
    // "FXAA", NVIDIA white paper, 2009; the direction-of-edge variant of FXAA 3.11 for consoles):
    // where the contrast among a pixel and its four diagonal neighbours stays under
    // EDGE_THRESHOLD of the brightest of them (and under EDGE_THRESHOLD_MIN) the pixel is left as
    // it is, so a face's flat interior, and its legend colour, is never touched; on an edge it is
    // blended along the edge by at most SPAN_MAX pixels. Done at the end instead, it would also
    // blur every line one pixel wide, the dotted outlines' dots among them, into the faces beside.
    const EDGE_THRESHOLD = 0.125, EDGE_THRESHOLD_MIN = 0.0625, REDUCE_MUL = 1 / 8, REDUCE_MIN = 1 / 128, SPAN_MAX = 8;
    const FXAA_GLSL = `vec3 fxaa(sampler2D t,vec2 uv,vec2 px){vec3 m=texture2D(t,uv).rgb;const vec3 W=vec3(0.299,0.587,0.114);
 vec3 nw=texture2D(t,uv+vec2(-1.,-1.)*px).rgb,ne=texture2D(t,uv+vec2(1.,-1.)*px).rgb,sw=texture2D(t,uv+vec2(-1.,1.)*px).rgb,se=texture2D(t,uv+vec2(1.,1.)*px).rgb;
 float lm=dot(m,W),lnw=dot(nw,W),lne=dot(ne,W),lsw=dot(sw,W),lse=dot(se,W);
 float lo=min(lm,min(min(lnw,lne),min(lsw,lse))),hi=max(lm,max(max(lnw,lne),max(lsw,lse)));
 if(hi-lo<max(${EDGE_THRESHOLD_MIN.toFixed(6)},hi*${EDGE_THRESHOLD.toFixed(6)}))return m;
 vec2 dir=vec2(-((lnw+lne)-(lsw+lse)),(lnw+lsw)-(lne+lse));
 float reduce=max((lnw+lne+lsw+lse)*${(0.25 * REDUCE_MUL).toFixed(6)},${REDUCE_MIN.toFixed(6)}),scale=1./(min(abs(dir.x),abs(dir.y))+reduce);
 dir=clamp(dir*scale,vec2(-${SPAN_MAX.toFixed(1)}),vec2(${SPAN_MAX.toFixed(1)}))*px;
 vec3 a=.5*(texture2D(t,uv+dir*(1./3.-.5)).rgb+texture2D(t,uv+dir*(2./3.-.5)).rgb);
 vec3 b=a*.5+.25*(texture2D(t,uv-dir*.5).rgb+texture2D(t,uv+dir*.5).rgb);float lb=dot(b,W);
 return lb<lo||lb>hi?a:b;}`;
    function create(gl) {
        const half = gl.getExtension('OES_texture_half_float');
        const colour = gl.getExtension('EXT_color_buffer_half_float');
        const depthTextures = gl.getExtension('WEBGL_depth_texture');
        let supported = !!(half && colour), width = 0, height = 0;
        let depth = null, depthTexture = null, copy = null;
        let targets = [], program = null, quad = null;
        // Whether the depth texture failed to make a complete framebuffer once, so the frame keeps
        // a renderbuffer from then on.
        let depthTextureRefused = !depthTextures;
        const originalProgram = gl.getParameter(gl.CURRENT_PROGRAM);
        function shader(type, source) {
            const value = gl.createShader(type);
            gl.shaderSource(value, source);
            gl.compileShader(value);
            if (!gl.getShaderParameter(value, gl.COMPILE_STATUS))
                throw Error(gl.getShaderInfoLog(value));
            return value;
        }
        let texel = null;
        if (supported) {
            const vs = shader(gl.VERTEX_SHADER, 'attribute vec2 p;varying vec2 uv;void main(){uv=p*.5+.5;gl_Position=vec4(p,0.,1.);}');
            // High precision where the device has it: a pixel's place across a wide screen
            // (gl_FragCoord times the texel's size) needs more than 16-bit floats.
            // ``present``: 0 composes the transparency, 1 copies the frame, 2 smooths it (FXAA).
            const fs = shader(gl.FRAGMENT_SHADER, `#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
varying vec2 uv;uniform sampler2D accum;uniform sampler2D reveal;uniform sampler2D base;uniform int present;uniform vec2 texel;${FXAA_GLSL}
void main(){if(present==1){gl_FragColor=texture2D(base,uv);return;}if(present==2){gl_FragColor=vec4(fxaa(base,gl_FragCoord.xy*texel,texel),1.);return;}
 vec4 a=texture2D(accum,uv);float r=texture2D(reveal,uv).r;gl_FragColor=vec4(a.rgb/max(a.a,0.0001),1.-r);}`);
            program = gl.createProgram();
            gl.attachShader(program, vs);
            gl.attachShader(program, fs);
            gl.linkProgram(program);
            gl.deleteShader(vs);
            gl.deleteShader(fs);
            if (!gl.getProgramParameter(program, gl.LINK_STATUS))
                throw Error(gl.getProgramInfoLog(program));
            texel = gl.getUniformLocation(program, 'texel');
            quad = gl.createBuffer();
            gl.bindBuffer(gl.ARRAY_BUFFER, quad);
            gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
        }
        function releaseTargets() {
            targets.forEach(t => { gl.deleteTexture(t.texture); gl.deleteFramebuffer(t.framebuffer); });
            targets = [];
            if (depth)
                gl.deleteRenderbuffer(depth);
            depth = null;
            if (depthTexture)
                gl.deleteTexture(depthTexture);
            depthTexture = null;
            if (copy)
                gl.deleteTexture(copy);
            copy = null;
        }
        function attachDepth(target) {
            gl.bindFramebuffer(gl.FRAMEBUFFER, target);
            if (depthTexture)
                gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_STENCIL_ATTACHMENT, gl.TEXTURE_2D, depthTexture, 0);
            else
                gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_STENCIL_ATTACHMENT, gl.RENDERBUFFER, depth);
        }
        function allocate(w, h) {
            releaseTargets();
            width = w;
            height = h;
            if (!depthTextureRefused) {
                depthTexture = gl.createTexture();
                gl.bindTexture(gl.TEXTURE_2D, depthTexture);
                for (const [name, value] of [[gl.TEXTURE_MIN_FILTER, gl.NEAREST], [gl.TEXTURE_MAG_FILTER, gl.NEAREST], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]])
                    gl.texParameteri(gl.TEXTURE_2D, name, value);
                gl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_STENCIL, w, h, 0, gl.DEPTH_STENCIL, depthTextures.UNSIGNED_INT_24_8_WEBGL, null);
            }
            else {
                depth = gl.createRenderbuffer();
                gl.bindRenderbuffer(gl.RENDERBUFFER, depth);
                gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_STENCIL, w, h);
            }
            // A copy of the frame for FXAA to read while it draws into the frame, read with linear
            // filtering, since FXAA samples between pixels along an edge.
            copy = gl.createTexture();
            gl.bindTexture(gl.TEXTURE_2D, copy);
            for (const [name, value] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]])
                gl.texParameteri(gl.TEXTURE_2D, name, value);
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
            for (const type of [gl.UNSIGNED_BYTE, half.HALF_FLOAT_OES, gl.UNSIGNED_BYTE]) {
                const texture = gl.createTexture();
                gl.bindTexture(gl.TEXTURE_2D, texture);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
                gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0, gl.RGBA, type, null);
                const framebuffer = gl.createFramebuffer();
                gl.bindFramebuffer(gl.FRAMEBUFFER, framebuffer);
                gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
                attachDepth(framebuffer);
                targets.push({ texture, framebuffer });
                if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
                    // A device that takes the depth texture but cannot draw with it keeps the
                    // renderbuffer, without ambient occlusion, rather than losing transparency.
                    if (depthTexture) {
                        depthTextureRefused = true;
                        allocate(w, h);
                        return;
                    }
                    releaseTargets();
                    supported = false;
                    break;
                }
            }
            gl.bindFramebuffer(gl.FRAMEBUFFER, null);
            gl.bindTexture(gl.TEXTURE_2D, null);
        }
        function fullscreen(present) {
            gl.useProgram(program);
            gl.disable(gl.DEPTH_TEST);
            gl.depthMask(false);
            const attribute = gl.getAttribLocation(program, 'p');
            const count = gl.getParameter(gl.MAX_VERTEX_ATTRIBS);
            for (let i = 0; i < count; ++i)
                gl.disableVertexAttribArray(i);
            gl.bindBuffer(gl.ARRAY_BUFFER, quad);
            gl.enableVertexAttribArray(attribute);
            gl.vertexAttribPointer(attribute, 2, gl.FLOAT, false, 0, 0);
            ['base', 'accum', 'reveal'].forEach((name, i) => {
                const texture = i > 0 ? targets[i].texture : present === 0 ? targets[1].texture : present === 2 ? copy : targets[0].texture;
                gl.activeTexture(gl.TEXTURE0 + i);
                gl.bindTexture(gl.TEXTURE_2D, texture);
                gl.uniform1i(gl.getUniformLocation(program, name), i);
            });
            gl.uniform1i(gl.getUniformLocation(program, 'present'), present);
            gl.uniform2f(texel, 1 / Math.max(1, width), 1 / Math.max(1, height));
            gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
            for (let i = 0; i < 3; ++i) {
                gl.activeTexture(gl.TEXTURE0 + i);
                gl.bindTexture(gl.TEXTURE_2D, null);
            }
            gl.activeTexture(gl.TEXTURE0);
            gl.enable(gl.DEPTH_TEST);
            gl.depthMask(true);
        }
        return {
            get supported() { return supported; },
            /** The frame's depth (and stencil) as a texture, or null where the device keeps it in a
                renderbuffer or the frame is drawn straight onto the canvas. */
            get depth() { return supported ? depthTexture : null; },
            begin(w, h) {
                if (supported && (w !== width || h !== height))
                    allocate(w, h);
                gl.bindFramebuffer(gl.FRAMEBUFFER, supported ? targets[0].framebuffer : null);
                gl.viewport(0, 0, w, h);
                gl.depthMask(true);
                gl.enable(gl.DEPTH_TEST);
                // The stencil marks, frame by frame, where something other than the ground is
                // drawn (scene_page draw), so it starts clear.
                gl.clearColor(0, 0, 0, 1);
                gl.clearStencil(0);
                gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT | gl.STENCIL_BUFFER_BIT);
            },
            /** Runs ``draw`` onto the frame with its depth and stencil taken off it, so that ``draw``
                may read the depth texture: WebGL refuses to draw into a framebuffer while a texture
                attached to it is bound for reading. They are put back after. */
            withoutDepth(draw) {
                if (!supported || !depthTexture)
                    return;
                gl.bindFramebuffer(gl.FRAMEBUFFER, targets[0].framebuffer);
                gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_STENCIL_ATTACHMENT, gl.TEXTURE_2D, null, 0);
                try {
                    draw();
                }
                finally {
                    attachDepth(targets[0].framebuffer);
                }
            },
            /** Binds the frame again (after a pass drawn into another target). */
            bindFrame() { gl.bindFramebuffer(gl.FRAMEBUFFER, supported ? targets[0].framebuffer : null); gl.viewport(0, 0, width, height); },
            blend(drawPass) {
                const previous = gl.getParameter(gl.CURRENT_PROGRAM);
                if (!supported) {
                    // Opaque depth-tested surfaces remain deterministic on older GPUs.
                    gl.disable(gl.BLEND);
                    gl.depthMask(true);
                    drawPass(3);
                    return;
                }
                gl.enable(gl.BLEND);
                gl.depthMask(false);
                gl.bindFramebuffer(gl.FRAMEBUFFER, targets[1].framebuffer);
                gl.clearColor(0, 0, 0, 0);
                gl.clear(gl.COLOR_BUFFER_BIT);
                gl.blendFunc(gl.ONE, gl.ONE);
                drawPass(1);
                gl.bindFramebuffer(gl.FRAMEBUFFER, targets[2].framebuffer);
                gl.clearColor(1, 1, 1, 1);
                gl.clear(gl.COLOR_BUFFER_BIT);
                gl.blendFunc(gl.ZERO, gl.ONE_MINUS_SRC_ALPHA);
                drawPass(2);
                gl.bindFramebuffer(gl.FRAMEBUFFER, targets[0].framebuffer);
                gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
                fullscreen(0);
                gl.useProgram(previous);
            },
            /** Smooths the edges drawn into the frame so far (FXAA). The caller's program, tests,
                blending and depth mask are as they were after. */
            antialias() {
                if (!supported || !copy)
                    return;
                const previous = gl.getParameter(gl.CURRENT_PROGRAM), depthMask = gl.getParameter(gl.DEPTH_WRITEMASK);
                const switches = [gl.STENCIL_TEST, gl.DEPTH_TEST, gl.BLEND, gl.POLYGON_OFFSET_FILL].map(cap => [cap, gl.isEnabled(cap)]);
                gl.bindFramebuffer(gl.FRAMEBUFFER, targets[0].framebuffer);
                gl.viewport(0, 0, width, height);
                gl.activeTexture(gl.TEXTURE0);
                gl.bindTexture(gl.TEXTURE_2D, copy);
                gl.copyTexSubImage2D(gl.TEXTURE_2D, 0, 0, 0, 0, 0, width, height);
                gl.bindTexture(gl.TEXTURE_2D, null);
                switches.forEach(([cap]) => gl.disable(cap));
                fullscreen(2);
                switches.forEach(([cap, on]) => { if (on)
                    gl.enable(cap);
                else
                    gl.disable(cap); });
                gl.depthMask(depthMask);
                gl.useProgram(previous);
            },
            present() {
                if (!supported)
                    return;
                const previous = gl.getParameter(gl.CURRENT_PROGRAM);
                gl.bindFramebuffer(gl.FRAMEBUFFER, null);
                gl.disable(gl.BLEND);
                fullscreen(1);
                gl.useProgram(previous);
            },
            dispose() {
                releaseTargets();
                if (program)
                    gl.deleteProgram(program);
                if (quad)
                    gl.deleteBuffer(quad);
                program = quad = null;
                supported = false;
                gl.bindFramebuffer(gl.FRAMEBUFFER, null);
                gl.useProgram(originalProgram);
            }
        };
    }
    return { create };
})();
