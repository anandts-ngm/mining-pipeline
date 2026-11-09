// scene_tools.js is generated from scene_tools.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The slice plane, the measuring pick and the map furniture's arithmetic. Positions here are
   scene-relative (world minus the scene origin), in true metres; the GPU draws elevations
   multiplied by the vertical exaggeration. */
const SceneTools = (() => {
    // Shared by every program that draws scene geometry, so a sliced-away fragment is neither
    // drawn, picked nor measured. Mode 1 keeps a vertical slab, mode 2 cuts away everything above
    // an elevation.
    const CLIP_GLSL = `uniform int clipMode;uniform vec2 clipC;uniform vec2 clipN;uniform float clipW;uniform float clipZ;
bool clipped(vec3 q){if(clipMode==1)return abs(dot(q.xy-clipC,clipN))>clipW*0.5;if(clipMode==2)return q.z>clipZ;return false;}`;
    function clipLocations(gl, program) {
        return { mode: gl.getUniformLocation(program, 'clipMode'), c: gl.getUniformLocation(program, 'clipC'), n: gl.getUniformLocation(program, 'clipN'), w: gl.getUniformLocation(program, 'clipW'), z: gl.getUniformLocation(program, 'clipZ') };
    }
    function applyClip(gl, at, clip) {
        const c = clip || { mode: 0 };
        gl.uniform1i(at.mode, c.mode || 0);
        gl.uniform2f(at.c, c.c?.[0] || 0, c.c?.[1] || 0);
        gl.uniform2f(at.n, c.n?.[0] || 1, c.n?.[1] || 0);
        gl.uniform1f(at.w, c.w || 1);
        gl.uniform1f(at.z, c.z || 0);
    }
    function kept(clip, x, y, z) {
        if (!clip || !clip.mode)
            return true;
        if (clip.mode === 1)
            return Math.abs((x - clip.c[0]) * clip.n[0] + (y - clip.c[1]) * clip.n[1]) <= clip.w / 2;
        return z <= clip.z;
    }
    // A section striking ``azimuth`` (degrees from grid north) through ``centre``: its normal.
    function slab(azimuth, centre, offset, width) {
        const a = azimuth * Math.PI / 180, n = [Math.cos(a), -Math.sin(a)];
        return { mode: 1, n, c: [centre[0] + n[0] * offset, centre[1] + n[1] * offset], w: width };
    }
    function invert(m) {
        const inv = new Float64Array(16);
        inv[0] = m[5] * m[10] * m[15] - m[5] * m[11] * m[14] - m[9] * m[6] * m[15] + m[9] * m[7] * m[14] + m[13] * m[6] * m[11] - m[13] * m[7] * m[10];
        inv[4] = -m[4] * m[10] * m[15] + m[4] * m[11] * m[14] + m[8] * m[6] * m[15] - m[8] * m[7] * m[14] - m[12] * m[6] * m[11] + m[12] * m[7] * m[10];
        inv[8] = m[4] * m[9] * m[15] - m[4] * m[11] * m[13] - m[8] * m[5] * m[15] + m[8] * m[7] * m[13] + m[12] * m[5] * m[11] - m[12] * m[7] * m[9];
        inv[12] = -m[4] * m[9] * m[14] + m[4] * m[10] * m[13] + m[8] * m[5] * m[14] - m[8] * m[6] * m[13] - m[12] * m[5] * m[10] + m[12] * m[6] * m[9];
        inv[1] = -m[1] * m[10] * m[15] + m[1] * m[11] * m[14] + m[9] * m[2] * m[15] - m[9] * m[3] * m[14] - m[13] * m[2] * m[11] + m[13] * m[3] * m[10];
        inv[5] = m[0] * m[10] * m[15] - m[0] * m[11] * m[14] - m[8] * m[2] * m[15] + m[8] * m[3] * m[14] + m[12] * m[2] * m[11] - m[12] * m[3] * m[10];
        inv[9] = -m[0] * m[9] * m[15] + m[0] * m[11] * m[13] + m[8] * m[1] * m[15] - m[8] * m[3] * m[13] - m[12] * m[1] * m[11] + m[12] * m[3] * m[9];
        inv[13] = m[0] * m[9] * m[14] - m[0] * m[10] * m[13] - m[8] * m[1] * m[14] + m[8] * m[2] * m[13] + m[12] * m[1] * m[10] - m[12] * m[2] * m[9];
        inv[2] = m[1] * m[6] * m[15] - m[1] * m[7] * m[14] - m[5] * m[2] * m[15] + m[5] * m[3] * m[14] + m[13] * m[2] * m[7] - m[13] * m[3] * m[6];
        inv[6] = -m[0] * m[6] * m[15] + m[0] * m[7] * m[14] + m[4] * m[2] * m[15] - m[4] * m[3] * m[14] - m[12] * m[2] * m[7] + m[12] * m[3] * m[6];
        inv[10] = m[0] * m[5] * m[15] - m[0] * m[7] * m[13] - m[4] * m[1] * m[15] + m[4] * m[3] * m[13] + m[12] * m[1] * m[7] - m[12] * m[3] * m[5];
        inv[14] = -m[0] * m[5] * m[14] + m[0] * m[6] * m[13] + m[4] * m[1] * m[14] - m[4] * m[2] * m[13] - m[12] * m[1] * m[6] + m[12] * m[2] * m[5];
        inv[3] = -m[1] * m[6] * m[11] + m[1] * m[7] * m[10] + m[5] * m[2] * m[11] - m[5] * m[3] * m[10] - m[9] * m[2] * m[7] + m[9] * m[3] * m[6];
        inv[7] = m[0] * m[6] * m[11] - m[0] * m[7] * m[10] - m[4] * m[2] * m[11] + m[4] * m[3] * m[10] + m[8] * m[2] * m[7] - m[8] * m[3] * m[6];
        inv[11] = -m[0] * m[5] * m[11] + m[0] * m[7] * m[9] + m[4] * m[1] * m[11] - m[4] * m[3] * m[9] - m[8] * m[1] * m[7] + m[8] * m[3] * m[5];
        inv[15] = m[0] * m[5] * m[10] - m[0] * m[6] * m[9] - m[1] * m[4] * m[10] + m[1] * m[6] * m[8] + m[2] * m[4] * m[9] - m[2] * m[5] * m[8];
        const det = m[0] * inv[0] + m[1] * inv[4] + m[2] * inv[8] + m[3] * inv[12];
        if (!det)
            return null;
        for (let i = 0; i < 16; i++)
            inv[i] /= det;
        return inv;
    }
    // Depth is packed into the colour channels, as WebGL 1 cannot read a depth buffer back.
    const DEPTH_VS = `attribute vec3 p;uniform mat4 mvp;uniform float vex;varying vec3 wp;void main(){wp=p;gl_Position=mvp*vec4(p.x,p.y,p.z*vex,1.0);}`;
    const DEPTH_FS = `#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
varying vec3 wp;${CLIP_GLSL}
void main(){if(clipped(wp))discard;vec4 e=fract(gl_FragCoord.z*vec4(1.,255.,65025.,16581375.));e-=e.yzww*vec4(1./255.,1./255.,1./255.,0.);gl_FragColor=e;}`;
    function depthPicker(gl) {
        function shader(type, source) { const s = gl.createShader(type); gl.shaderSource(s, source); gl.compileShader(s); return s; }
        const program = gl.createProgram();
        gl.attachShader(program, shader(gl.VERTEX_SHADER, DEPTH_VS));
        gl.attachShader(program, shader(gl.FRAGMENT_SHADER, DEPTH_FS));
        gl.linkProgram(program);
        const at = { p: gl.getAttribLocation(program, 'p'), mvp: gl.getUniformLocation(program, 'mvp'), vex: gl.getUniformLocation(program, 'vex'), clip: clipLocations(gl, program) };
        const framebuffer = gl.createFramebuffer(), texture = gl.createTexture(), depth = gl.createRenderbuffer();
        let size = '', revision = -1;
        // ``meshes()`` lists what is drawn now ({vb, ib, count, type} or {vb, count, tri}).
        function render(view) {
            const { width, height } = gl.canvas, requested = `${width}:${height}`;
            gl.bindFramebuffer(gl.FRAMEBUFFER, framebuffer);
            if (size !== requested) {
                gl.bindTexture(gl.TEXTURE_2D, texture);
                gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
                gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
                gl.bindRenderbuffer(gl.RENDERBUFFER, depth);
                gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT16, width, height);
                gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, depth);
                size = requested;
                revision = -1;
            }
            if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE)
                return false;
            if (revision === view.revision)
                return true;
            gl.viewport(0, 0, width, height);
            gl.useProgram(program);
            gl.disable(gl.BLEND);
            gl.enable(gl.DEPTH_TEST);
            gl.depthMask(true);
            gl.depthFunc(gl.LESS);
            gl.clearColor(1, 1, 1, 1);
            gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
            gl.clearColor(0, 0, 0, 0);
            for (let i = 0; i < gl.getParameter(gl.MAX_VERTEX_ATTRIBS); i++)
                gl.disableVertexAttribArray(i);
            gl.uniformMatrix4fv(at.mvp, false, view.mvp);
            gl.uniform1f(at.vex, view.vexag);
            applyClip(gl, at.clip, view.clip);
            for (const mesh of view.meshes()) {
                if (!mesh || !mesh.count)
                    continue;
                gl.bindBuffer(gl.ARRAY_BUFFER, mesh.vb);
                gl.enableVertexAttribArray(at.p);
                gl.vertexAttribPointer(at.p, 3, gl.FLOAT, false, 0, 0);
                if (mesh.ib) {
                    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, mesh.ib);
                    gl.drawElements(mesh.mode ?? gl.TRIANGLES, mesh.count, mesh.type ?? gl.UNSIGNED_SHORT, 0);
                }
                else if (mesh.tri)
                    gl.drawArrays(gl.TRIANGLES, 0, mesh.count);
            }
            revision = view.revision;
            return true;
        }
        // The scene-relative point drawn under a client pixel, or null where nothing is drawn.
        function pick(view, clientX, clientY) {
            const rect = gl.canvas.getBoundingClientRect();
            if (clientX < rect.left || clientY < rect.top || clientX >= rect.right || clientY >= rect.bottom)
                return null;
            const previous = gl.getParameter(gl.CURRENT_PROGRAM);
            try {
                if (!render(view))
                    return null;
                const x = Math.floor((clientX - rect.left) * gl.canvas.width / rect.width), y = gl.canvas.height - 1 - Math.floor((clientY - rect.top) * gl.canvas.height / rect.height);
                const pixel = new Uint8Array(4);
                gl.readPixels(x, y, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
                const z = pixel[0] / 255 + pixel[1] / 65025 + pixel[2] / 16581375 + pixel[3] / 4228250625;
                if (z >= 0.999999)
                    return null;
                const inverse = invert(view.mvp);
                if (!inverse)
                    return null;
                const ndc = [(x + 0.5) / gl.canvas.width * 2 - 1, (y + 0.5) / gl.canvas.height * 2 - 1, z * 2 - 1, 1], out = [0, 0, 0, 0];
                for (let i = 0; i < 4; i++)
                    for (let j = 0; j < 4; j++)
                        out[i] += inverse[j * 4 + i] * ndc[j];
                if (!out[3])
                    return null;
                return [out[0] / out[3], out[1] / out[3], out[2] / out[3] / view.vexag];
            }
            finally {
                gl.bindFramebuffer(gl.FRAMEBUFFER, null);
                gl.useProgram(previous);
            }
        }
        return { pick, changed: () => { revision = -1; } };
    }
    // From A to B: slope and horizontal distance, rise, grid azimuth and plunge (down positive).
    function measure(a, b) {
        const dx = b[0] - a[0], dy = b[1] - a[1], dz = b[2] - a[2], horizontal = Math.hypot(dx, dy);
        return { slope: Math.hypot(horizontal, dz), horizontal, vertical: dz,
            azimuth: horizontal ? (Math.atan2(dx, dy) * 180 / Math.PI + 360) % 360 : null,
            plunge: Math.atan2(-dz, horizontal) * 180 / Math.PI };
    }
    // A round length (1, 2 or 5 times a power of ten) near ``metres``.
    function niceLength(metres) {
        if (!(metres > 0))
            return 0;
        const power = Math.pow(10, Math.floor(Math.log10(metres))), n = metres / power;
        return (n >= 5 ? 5 : n >= 2 ? 2 : 1) * power;
    }
    function crsName(scene) {
        const match = /^(?:PROJCRS|PROJCS)\["([^"]+)"/.exec(scene.frame?.horizontal_crs || '');
        return match ? `${match[1]} (EPSG:${scene.epsg})` : `EPSG:${scene.epsg}`;
    }
    return { CLIP_GLSL, clipLocations, applyClip, kept, slab, invert, depthPicker, measure, niceLength, crsName };
})();
