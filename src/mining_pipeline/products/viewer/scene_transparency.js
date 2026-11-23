// scene_transparency.js is generated from scene_transparency.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* Weighted blended transparency: McGuire & Bavoil, JCGT 2(2), 2013.
   Accumulation and revealage share opaque depth; intersecting shells need no triangle sort. */
const SceneTransparency = (() => {
    function create(gl) {
        const half = gl.getExtension('OES_texture_half_float');
        const colour = gl.getExtension('EXT_color_buffer_half_float');
        let supported = !!(half && colour), width = 0, height = 0;
        let depth = null, targets = [], program = null, quad = null;
        const originalProgram = gl.getParameter(gl.CURRENT_PROGRAM);
        function shader(type, source) {
            const value = gl.createShader(type);
            gl.shaderSource(value, source);
            gl.compileShader(value);
            if (!gl.getShaderParameter(value, gl.COMPILE_STATUS))
                throw Error(gl.getShaderInfoLog(value));
            return value;
        }
        if (supported) {
            const vs = shader(gl.VERTEX_SHADER, 'attribute vec2 p;varying vec2 uv;void main(){uv=p*.5+.5;gl_Position=vec4(p,0.,1.);}');
            const fs = shader(gl.FRAGMENT_SHADER, 'precision mediump float;varying vec2 uv;uniform sampler2D accum;uniform sampler2D reveal;uniform sampler2D base;uniform int present;void main(){if(present==1){gl_FragColor=texture2D(base,uv);return;}vec4 a=texture2D(accum,uv);float r=texture2D(reveal,uv).r;gl_FragColor=vec4(a.rgb/max(a.a,0.0001),1.-r);}');
            program = gl.createProgram();
            gl.attachShader(program, vs);
            gl.attachShader(program, fs);
            gl.linkProgram(program);
            gl.deleteShader(vs);
            gl.deleteShader(fs);
            if (!gl.getProgramParameter(program, gl.LINK_STATUS))
                throw Error(gl.getProgramInfoLog(program));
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
        }
        function allocate(w, h) {
            releaseTargets();
            width = w;
            height = h;
            depth = gl.createRenderbuffer();
            gl.bindRenderbuffer(gl.RENDERBUFFER, depth);
            gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_STENCIL, w, h);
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
                gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_STENCIL_ATTACHMENT, gl.RENDERBUFFER, depth);
                targets.push({ texture, framebuffer });
                if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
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
                gl.activeTexture(gl.TEXTURE0 + i);
                gl.bindTexture(gl.TEXTURE_2D, targets[!present && i === 0 ? 1 : i].texture);
                gl.uniform1i(gl.getUniformLocation(program, name), i);
            });
            gl.uniform1i(gl.getUniformLocation(program, 'present'), present ? 1 : 0);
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
                fullscreen(false);
                gl.useProgram(previous);
            },
            present() {
                if (!supported)
                    return;
                const previous = gl.getParameter(gl.CURRENT_PROGRAM);
                gl.bindFramebuffer(gl.FRAMEBUFFER, null);
                gl.disable(gl.BLEND);
                fullscreen(true);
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
