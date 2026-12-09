// scene_shading.js is generated from scene_shading.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* What the view's light and shading share (scene_three lights the solids with three.js's own
   lights from KEY_LIGHT): the conversion of the solids' light to sRGB, the plainer light of its
   point markers and proposed trenches, the normals at a body's corners and which way a closed
   surface faces. Sections, sample markers and drill symbols are drawn unlit in their own
   colours, so they equal their legends; none of this touches them. Everything here is
   presentation: it changes how a surface looks, never where it is or what value it carries. */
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
    // The plainer light of what is not a solid: a point log's marker and a proposed trench's walls
    // and floor. ``plainLight`` gives the share of its colour a surface facing ``n`` (in view
    // space) is drawn at: 45 %, and the rest by how squarely it faces the key light from either
    // side, so it reads its slope.
    const PLAIN_GLSL = `float plainLight(vec3 n){return 0.45+0.55*abs(dot(normalize(n),${key}));}`;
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
    /** Unit normals at a surface's corners (``positions`` three per vertex, ``faces`` three per
        triangle, wound alike), each the mean of its triangles' normals weighed by their areas. A
        body is lit face by face, each face by its own normal (scene_three's flatShading), so
        these only push its halo out along its corners, which keeps the halo closed; nothing is
        smoothed. */
    function cornerNormals(positions, faces) {
        const normals = new Float32Array(positions.length);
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
        // A corner whose normals cancel (no area, or triangles wound against each other) points
        // straight up.
        for (let k = 0; k < normals.length; k += 3) {
            const length = Math.hypot(normals[k], normals[k + 1], normals[k + 2]);
            if (length > 1e-12) {
                normals[k] /= length;
                normals[k + 1] /= length;
                normals[k + 2] /= length;
            }
            else {
                normals[k] = 0;
                normals[k + 1] = 0;
                normals[k + 2] = 1;
            }
        }
        return normals;
    }
    return { GLSL, PLAIN_GLSL, KEY_LIGHT, number, outwardSign, cornerNormals };
})();
