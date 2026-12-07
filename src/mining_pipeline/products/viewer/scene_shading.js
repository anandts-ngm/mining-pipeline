// scene_shading.js is generated from scene_shading.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* How the page lights the meshes it shades: the bodies, their shells and the geological surfaces.
   Draped images, sections, sample markers and drill symbols are drawn unlit in their own colours,
   so they equal their legends; none of this touches them. Everything here is presentation: it
   changes how a surface looks, never where it is or what value it carries. */
const SceneShading = (() => {
    // Three lights, as a body is lit on an overcast day with the sun behind the reader: a key
    // light from the viewer's upper right (it turns with the camera, so the side the reader looks
    // at is always lit), and a sky above and the ground below (a hemisphere light), so a face
    // turned up reads lighter than one turned down from any side. Sky and ground are neutral grey:
    // a tinted sky would shift every legend colour's hue on the faces it lights.
    // The light is soft and even, as Leapfrog Geo, GOCAD and ParaView light geological solids:
    // the key gives about 60 % of the light of a face lit head-on and the sky and ground the rest,
    // so a face turned from the key keeps at least a quarter of its colour's light (it kept 6 %
    // under a key of 1.0 and a ground of 0.08, nearly black), and the shape is read from the
    // ambient occlusion (SceneOcclusion) instead of a hard shadow side. The sky's lead over the
    // ground sets how far a face lit head-on drifts from its legend colour between a level and a
    // plan view, so as a share of the light under EXPOSURE it is kept below the 0.21 it had under
    // the harder light (0.20 here).
    const KEY = 0.6, SKY = 0.45, GROUND = 0.25;
    // A face square to the key light gets the key's full strength and the sky's share by how far
    // it faces up, which turns with the camera: 0.65 in a level view, 0.93 in a plan view and at
    // most 0.96 looking steeply down. The exposure makes such a face exactly as bright as its
    // colour where that share is 0.8, between them, so a face lit head-on shows its legend colour
    // in any view from level to plan.
    const REFERENCE_SKY_SHARE = 0.8;
    const EXPOSURE = 1 / (KEY + GROUND + (SKY - GROUND) * REFERENCE_SKY_SHARE);
    // The light adds in linear colour and is converted to sRGB once, at the end. Above SHOULDER a
    // colour rolls off smoothly toward white instead of clipping: the shoulder of the Khronos PBR
    // Neutral tone mapper (Khronos Group 2024, github.com/KhronosGroup/ToneMapping), its rational
    // compression and its desaturation of 0.15. Its toe is left out, since it offsets the 4 %
    // specular reflection physically based materials add, which these do not, and the shoulder
    // starts at 0.9 instead of 0.76, so the brightest legend colours are hardly compressed. An
    // S-shaped film curve cannot keep the legends: the ACES fits of Narkowicz (2015) and Hill
    // leave the shell colours up to 9.4 and 10.5 CIEDE2000 from their swatches at their best
    // exposure. Lit head-on, every shell, certainty and coincidence colour is drawn within 1.4
    // CIEDE2000 of its swatch and a categorical one within 1.7, 0.7 on average, from level to
    // plan view (tests/test_scene_lighting.py).
    const SHOULDER = 0.9, DESATURATION = 0.15;
    // Every surface is matte (Lambertian): no highlight. A specular spot, however faint, makes a
    // body read as glazed plastic, and on a surface contoured from a block model it picks out
    // every facet the contouring left.
    // The page's background, behind everything drawn: a vertical gradient from a slate grey at
    // the top of the view to a dark one at its foot (``backdrop``), so the scene stands out from
    // it without sitting in a black void.
    const BACKDROP_TOP = [0.29, 0.345, 0.408], BACKDROP_BOTTOM = [0.106, 0.133, 0.165];
    const number = (value) => value.toFixed(6);
    // ``shaded`` takes an sRGB colour, a unit normal turned toward the viewer and the world's up,
    // both in view space, and returns the sRGB colour drawn.
    const GLSL = `const vec3 KEY_LIGHT=vec3(${[0.4, 0.3, 0.85].map(v => number(v / Math.hypot(0.4, 0.3, 0.85))).join(',')});
vec3 toLinear(vec3 c){return mix(c/12.92,pow((c+0.055)/1.055,vec3(2.4)),step(vec3(0.04045),c));}
vec3 toSrgb(vec3 c){c=clamp(c,0.,1.);return mix(c*12.92,1.055*pow(c,vec3(1./2.4))-0.055,step(vec3(0.0031308),c));}
vec3 shoulder(vec3 c){float peak=max(c.r,max(c.g,c.b));if(peak<=${number(SHOULDER)})return c;float d=${number(1 - SHOULDER)};float top=1.-d*d/(peak+d-${number(SHOULDER)});c*=top/peak;return mix(c,vec3(top),1.-1./(${number(DESATURATION)}*(peak-top)+1.));}
vec3 shaded(vec3 colour,vec3 n,vec3 up){float key=max(dot(n,KEY_LIGHT),0.),sky=0.5+0.5*dot(n,up);
 vec3 light=toLinear(colour)*(${number(KEY)}*key+mix(${number(GROUND)},${number(SKY)},sky))*${number(EXPOSURE)};
 return toSrgb(shoulder(light));}`;
    // The backdrop drawn over the whole view before anything else, the gradient's top at the top
    // of the view; it writes no depth.
    function backdrop(gl) {
        const shader = (type, source) => {
            const item = gl.createShader(type);
            gl.shaderSource(item, source);
            gl.compileShader(item);
            if (!gl.getShaderParameter(item, gl.COMPILE_STATUS))
                throw Error(gl.getShaderInfoLog(item));
            return item;
        };
        const program = gl.createProgram();
        gl.attachShader(program, shader(gl.VERTEX_SHADER, 'attribute vec2 p;varying float t;void main(){t=p.y*.5+.5;gl_Position=vec4(p,0.,1.);}'));
        gl.attachShader(program, shader(gl.FRAGMENT_SHADER, `precision mediump float;varying float t;void main(){gl_FragColor=vec4(mix(vec3(${BACKDROP_BOTTOM.map(number).join(',')}),vec3(${BACKDROP_TOP.map(number).join(',')}),t),1.);}`));
        gl.linkProgram(program);
        if (!gl.getProgramParameter(program, gl.LINK_STATUS))
            throw Error(gl.getProgramInfoLog(program));
        const quad = gl.createBuffer(), attribute = gl.getAttribLocation(program, 'p');
        gl.bindBuffer(gl.ARRAY_BUFFER, quad);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
        function draw() {
            const previous = gl.getParameter(gl.CURRENT_PROGRAM);
            gl.useProgram(program);
            gl.disable(gl.DEPTH_TEST);
            gl.depthMask(false);
            gl.disable(gl.BLEND);
            for (let i = 0; i < gl.getParameter(gl.MAX_VERTEX_ATTRIBS); i++)
                gl.disableVertexAttribArray(i);
            gl.bindBuffer(gl.ARRAY_BUFFER, quad);
            gl.enableVertexAttribArray(attribute);
            gl.vertexAttribPointer(attribute, 2, gl.FLOAT, false, 0, 0);
            gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
            gl.disableVertexAttribArray(attribute);
            gl.enable(gl.DEPTH_TEST);
            gl.depthMask(true);
            gl.useProgram(previous);
        }
        return { draw };
    }
    // A body's shading normals. A shell is contoured on its model's block of cells (on a grid two
    // times finer, isosurfaces.refine_grid), so a fixed level of the model as inverted, which takes no
    // surface smoothing (a Taubin pass would shrink a body one cell wide to nothing), is a stair of
    // flat faces at 45 and 90 degrees whose every edge the light picks out. Each vertex's normal,
    // first the mean of its triangles' normals weighed by their areas, is averaged with its
    // neighbours' NORMAL_PASSES times (a Laplacian diffusion of the normal field over the mesh,
    // the low-pass filtering of Taubin's signal processing approach, SIGGRAPH 1995, applied to the
    // normals alone), so the stair is shaded as the smooth surface it approximates, over about two
    // refined samples (25 m at a 25 m model cell). Only the shading changes: no vertex moves, the
    // silhouette is the contoured surface's own and every volume and depth is as computed.
    const NORMAL_PASSES = 2;
    /** Which way a closed surface's faces turn (``positions`` three per vertex, ``faces`` three per
        triangle, wound alike): 1 where the normals its faces give point out of it, -1 where they
        point in, by the sign of the volume they enclose. */
    function outwardSign(positions, faces) {
        // The volume is measured about the surface's own centre. A surface left with a few
        // unmatched edges, as a deposit body cut at the terrain may be, encloses no exact volume:
        // each gap adds the cone from the point the volume is measured about to the gap, which
        // grows with that point's distance. Measured about the recorded coordinates' origin,
        // millions of metres away, six of Nergui Undur's deposit bodies of 7 December 2026 came
        // out turned inward, and their halos were drawn inside them.
        const n = positions.length / 3, centre = [0, 0, 0];
        for (let k = 0; k < positions.length; k++)
            centre[k % 3] += positions[k] / n;
        const at = (k) => [positions[k] - centre[0], positions[k + 1] - centre[1], positions[k + 2] - centre[2]];
        let volume = 0;
        for (let k = 0; k < faces.length; k += 3) {
            const [ax, ay, az] = at(faces[k] * 3), [bx, by, bz] = at(faces[k + 1] * 3), [cx, cy, cz] = at(faces[k + 2] * 3);
            volume += ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx);
        }
        return volume < 0 ? -1 : 1;
    }
    /** Unit shading normals for a surface (``positions`` three per vertex, ``faces`` three per
        triangle, wound alike), smoothed over ``passes`` rings of neighbours. */
    function smoothNormals(positions, faces, passes = NORMAL_PASSES) {
        let normals = new Float32Array(positions.length);
        for (let i = 0; i < faces.length; i += 3) {
            const a = faces[i] * 3, b = faces[i + 1] * 3, c = faces[i + 2] * 3;
            const ux = positions[b] - positions[a], uy = positions[b + 1] - positions[a + 1], uz = positions[b + 2] - positions[a + 2];
            const vx = positions[c] - positions[a], vy = positions[c + 1] - positions[a + 1], vz = positions[c + 2] - positions[a + 2];
            const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
            for (const k of [a, b, c]) {
                normals[k] += nx;
                normals[k + 1] += ny;
                normals[k + 2] += nz;
            }
        }
        // A vertex whose normals cancel (no area, or triangles wound against each other) keeps the
        // normal it had, or straight up where it had none.
        const unit = (sum, previous) => {
            for (let k = 0; k < sum.length; k += 3) {
                const length = Math.hypot(sum[k], sum[k + 1], sum[k + 2]);
                if (length > 1e-12) {
                    sum[k] /= length;
                    sum[k + 1] /= length;
                    sum[k + 2] /= length;
                }
                else if (previous) {
                    sum[k] = previous[k];
                    sum[k + 1] = previous[k + 1];
                    sum[k + 2] = previous[k + 2];
                }
                else {
                    sum[k] = 0;
                    sum[k + 1] = 0;
                    sum[k + 2] = 1;
                }
            }
            return sum;
        };
        normals = unit(normals, null);
        for (let pass = 0; pass < passes; pass++) {
            const next = new Float32Array(normals.length);
            for (let i = 0; i < faces.length; i += 3) {
                const a = faces[i] * 3, b = faces[i + 1] * 3, c = faces[i + 2] * 3;
                const sx = normals[a] + normals[b] + normals[c], sy = normals[a + 1] + normals[b + 1] + normals[c + 1], sz = normals[a + 2] + normals[b + 2] + normals[c + 2];
                for (const k of [a, b, c]) {
                    next[k] += sx;
                    next[k + 1] += sy;
                    next[k + 2] += sz;
                }
            }
            normals = unit(next, normals);
        }
        return normals;
    }
    // A body's outline: its feature edges, computed once per surface the first time it is drawn
    // outlined, as three.js EdgesGeometry finds them, by the angle between the two triangles an
    // edge joins (``CREASE_DEGREES``); an edge only one triangle (or more than two) holds is
    // always drawn. Every other edge is drawn only while it lies on the silhouette, one of its
    // triangles facing the camera and the other away, which the vertex shader tests each frame.
    const CREASE_DEGREES = 60;
    const OUTLINE_COLOUR = [0.02, 0.02, 0.03];
    // Each line is drawn a little nearer the camera along its own sight line, 0.2 % of its
    // distance, so it shows over the two triangles it borders without moving on the screen.
    const PULL = 0.002;
    // Per vertex: the position (scene-relative metres), both triangles' normals and whether the
    // edge is always drawn.
    const STRIDE = 10;
    /** The edges of a surface (``positions`` scene-relative, three per vertex; ``faces`` three
        per triangle) as line vertices for ``draw``, two per edge. */
    function featureEdges(positions, faces, creaseDegrees = CREASE_DEGREES) {
        const triangles = faces.length / 3, normals = new Float64Array(faces.length), vertices = positions.length / 3;
        for (let t = 0; t < triangles; t++) {
            const a = faces[3 * t] * 3, b = faces[3 * t + 1] * 3, c = faces[3 * t + 2] * 3;
            const ux = positions[b] - positions[a], uy = positions[b + 1] - positions[a + 1], uz = positions[b + 2] - positions[a + 2];
            const vx = positions[c] - positions[a], vy = positions[c + 1] - positions[a + 1], vz = positions[c + 2] - positions[a + 2];
            const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx, length = Math.hypot(nx, ny, nz) || 1;
            normals[3 * t] = nx / length;
            normals[3 * t + 1] = ny / length;
            normals[3 * t + 2] = nz / length;
        }
        // Each edge as its two vertices, its two triangles and whether it is always drawn; a
        // triangle's side is an edge at most once, so there are at most as many as sides.
        const crease = Math.cos(creaseDegrees * Math.PI / 180), edges = new Int32Array(faces.length * 5);
        let count = 0;
        const emit = (from, to, one, two, always) => { edges.set([from, to, one, two, always ? 1 : 0], 5 * count++); };
        // The first triangle seen holding each edge, until a second pairs it (then -1).
        const first = new Map();
        for (let t = 0; t < triangles; t++)
            for (let side = 0; side < 3; side++) {
                const from = faces[3 * t + side], to = faces[3 * t + (side + 1) % 3], key = Math.min(from, to) * vertices + Math.max(from, to);
                const held = first.get(key);
                if (held === undefined)
                    first.set(key, t);
                else if (held >= 0) {
                    const cos = normals[3 * held] * normals[3 * t] + normals[3 * held + 1] * normals[3 * t + 1] + normals[3 * held + 2] * normals[3 * t + 2];
                    emit(from, to, held, t, cos < crease);
                    first.set(key, -1);
                }
                else
                    emit(from, to, t, t, true);
            }
        first.forEach((held, key) => { if (held >= 0)
            emit(Math.floor(key / vertices), key % vertices, held, held, true); });
        const out = new Float32Array(count * 2 * STRIDE);
        for (let k = 0; k < count; k++)
            for (let end = 0; end < 2; end++) {
                const vertex = edges[5 * k + end], one = edges[5 * k + 2], two = edges[5 * k + 3];
                out.set([positions[3 * vertex], positions[3 * vertex + 1], positions[3 * vertex + 2],
                    normals[3 * one], normals[3 * one + 1], normals[3 * one + 2], normals[3 * two], normals[3 * two + 1], normals[3 * two + 2], edges[5 * k + 4]], (2 * k + end) * STRIDE);
            }
        return out;
    }
    function outlines(gl) {
        function shader(type, source) {
            const item = gl.createShader(type);
            gl.shaderSource(item, source);
            gl.compileShader(item);
            if (!gl.getShaderParameter(item, gl.COMPILE_STATUS))
                throw Error(gl.getShaderInfoLog(item));
            return item;
        }
        const program = gl.createProgram();
        gl.attachShader(program, shader(gl.VERTEX_SHADER, `attribute vec3 p;attribute vec3 na;attribute vec3 nb;attribute float always;uniform mat4 proj;uniform mat4 mv;uniform float vex;varying vec3 wp;varying float keep;
void main(){wp=p;vec4 e=mv*vec4(p.x,p.y,p.z*vex,1.);vec3 a=(mv*vec4(na.xy,na.z/vex,0.)).xyz,b=(mv*vec4(nb.xy,nb.z/vex,0.)).xyz;
 keep=always>0.5||dot(a,e.xyz)*dot(b,e.xyz)<=0.?1.:0.;gl_Position=proj*vec4(e.xyz*${number(1 - PULL)},1.);}`));
        gl.attachShader(program, shader(gl.FRAGMENT_SHADER, `precision mediump float;uniform vec3 colour;varying vec3 wp;varying float keep;${SceneTools.CLIP_GLSL}
void main(){if(keep<0.5||clipped(wp))discard;gl_FragColor=vec4(colour,1.);}`));
        gl.linkProgram(program);
        if (!gl.getProgramParameter(program, gl.LINK_STATUS))
            throw Error(gl.getProgramInfoLog(program));
        const attributes = ['p', 'na', 'nb', 'always'].map(name => gl.getAttribLocation(program, name));
        const at = { proj: gl.getUniformLocation(program, 'proj'), mv: gl.getUniformLocation(program, 'mv'), vex: gl.getUniformLocation(program, 'vex'), colour: gl.getUniformLocation(program, 'colour') };
        const clip = SceneTools.clipLocations(gl, program);
        function build(positions, faces) {
            const lines = featureEdges(positions, faces), vb = gl.createBuffer();
            gl.bindBuffer(gl.ARRAY_BUFFER, vb);
            gl.bufferData(gl.ARRAY_BUFFER, lines, gl.STATIC_DRAW);
            return { vb, count: lines.length / STRIDE };
        }
        // Thin dark lines over what is drawn already, tested against its depth and writing none.
        function draw(items, view) {
            if (!items.length)
                return;
            const previous = gl.getParameter(gl.CURRENT_PROGRAM);
            gl.useProgram(program);
            gl.depthMask(false);
            gl.enable(gl.DEPTH_TEST);
            gl.disable(gl.BLEND);
            for (let i = 0; i < gl.getParameter(gl.MAX_VERTEX_ATTRIBS); i++)
                gl.disableVertexAttribArray(i);
            gl.uniformMatrix4fv(at.proj, false, view.proj);
            gl.uniformMatrix4fv(at.mv, false, new Float32Array(view.mv));
            gl.uniform1f(at.vex, view.vexag);
            gl.uniform3f(at.colour, OUTLINE_COLOUR[0], OUTLINE_COLOUR[1], OUTLINE_COLOUR[2]);
            SceneTools.applyClip(gl, clip, view.clip);
            for (const item of items) {
                if (!item.count)
                    continue;
                gl.bindBuffer(gl.ARRAY_BUFFER, item.vb);
                [3, 3, 3, 1].forEach((size, k) => { gl.enableVertexAttribArray(attributes[k]); gl.vertexAttribPointer(attributes[k], size, gl.FLOAT, false, STRIDE * 4, [0, 3, 6, 9][k] * 4); });
                gl.drawArrays(gl.LINES, 0, item.count);
            }
            attributes.forEach(location => gl.disableVertexAttribArray(location));
            gl.depthMask(true);
            gl.useProgram(previous);
        }
        return { build, draw };
    }
    return { GLSL, KEY, SKY, GROUND, EXPOSURE, CREASE_DEGREES, NORMAL_PASSES, BACKDROP_TOP, BACKDROP_BOTTOM, OUTLINE_COLOUR, OUTLINE_PULL: PULL, OUTLINE_STRIDE: STRIDE,
        backdrop, outwardSign, smoothNormals, featureEdges, outlines };
})();
