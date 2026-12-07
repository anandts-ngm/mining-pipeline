// scene_shading.js is generated from scene_shading.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* What the view's light and shading share (scene_three lights the solids with three.js's own
   lights from KEY_LIGHT): the conversion of the solids' light to sRGB, the plainer light of its
   lines and point markers, the bodies' shading normals, which way a closed surface faces, and the
   solids' feature outlines. Draped images, sections, sample markers and drill symbols are drawn
   unlit in their own colours, so they equal their legends; none of this touches them. Everything
   here is presentation: it changes how a surface looks, never where it is or what value it
   carries. */
const SceneShading = (() => {
    // A number as GLSL writes a float.
    const number = (value) => value.toFixed(6);
    // The key light's direction in view space, a unit vector to the viewer's upper right: it
    // turns with the camera, so the side the reader looks at is always lit (scene_three's key
    // light shines from it).
    const KEY_LIGHT = [0.4, 0.3, 0.85].map(v => v / Math.hypot(0.4, 0.3, 0.85));
    const key = `vec3(${KEY_LIGHT.map(number).join(',')})`;
    // The solids are lit in linear light and write their colour as sRGB (``toSrgb``), as the
    // legends hold their colours.
    const GLSL = `vec3 toSrgb(vec3 c){c=clamp(c,0.,1.);return mix(c*12.92,1.055*pow(c,vec3(1./2.4))-0.055,step(vec3(0.0031308),c));}`;
    // The plainer light of what is not a solid: a line of the frame, a point log's marker, and the
    // ground and its image while the reader shades them by the light. ``plainLight`` gives the
    // share of its colour a surface facing ``n`` (in view space) is drawn at: 45 %, and the rest
    // by how squarely it faces the key light from either side, so it reads its slope.
    const PLAIN_GLSL = `float plainLight(vec3 n){return 0.45+0.55*abs(dot(normalize(n),${key}));}`;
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
        per triangle) as line vertices, two per edge, STRIDE numbers each. */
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
    return { GLSL, PLAIN_GLSL, KEY_LIGHT, CREASE_DEGREES, NORMAL_PASSES, OUTLINE_COLOUR, OUTLINE_PULL: PULL, OUTLINE_STRIDE: STRIDE,
        number, outwardSign, smoothNormals, featureEdges };
})();
