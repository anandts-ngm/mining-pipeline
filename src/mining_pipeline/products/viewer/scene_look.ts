// scene_look.js is generated from scene_look.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* How the 3-D view looks, apart from what it shows (the look pass the owner said yes to on 8
   December 2026): the light, the see-through shells' rims and order, the haze and the sky, the
   ground's light, the hidden stretches of lines, the holes' lit tubes, and how the bodies drawn
   from model cells are drawn. Each is a switch under Display, with its default here (DEFAULTS),
   and none changes a value, a colour scale, a threshold or a body's extent: a body drawn from
   cells keeps its cells' facts (its details read them, ``body_dimensions``) however it is drawn.

   The light. The solids are lit by a key light carried with the camera and a sky above and
   ground below (scene_three). Soft light takes 0.2 of the key's share and gives it to the sky and
   the ground alike, so a face lit head-on keeps its legend's colour exactly (the key's share and
   the ground's share sum to the same, and the sky's lead over the ground is the same) while a face
   turned from the key keeps two thirds of its light rather than under a half; the solids' shapes
   are then read from their ambient occlusion, drawn at SOFT_OCCLUSION of its strength rather than
   OCCLUSION.

   See-through shells. Rim: a see-through face's opacity grows where it turns from the eye as the
   light through a thin shell of even thickness does (Beer and Lambert: a ray crosses
   1/cos of the shell's thickness, so an opacity a seen square on becomes 1-(1-a)^(1/cos)), which
   draws a shell's outline more firmly than its face. Order: the see-through pass adds the shells'
   colours weighted by their opacity alone (McGuire and Bavoil 2013), so where two nested shells
   overlap neither is in front; ordered, each shell is also weighted by how near it lies, falling
   e-fold for every 1/ORDER_STEEPNESS of the camera's distance from its pivot farther, so the
   nearer shell's colour leads, as it would if they were sorted, at no cost of sorting. A layer
   of opacity a laid over another leads it by 1/(1-a) when the two are sorted, so each surface's
   weight is held within sqrt(1-a) and 1/sqrt(1-a) of its own opacity: two shells far apart are
   weighed as a sorted pair, where an unbounded weight took the farther one's colour away. The
   see-through ground and sections are not ordered: the ground over the solids is a veil to see
   them through, and weighted by its nearness it covered an IP section hung below it in its own
   colour.

   Haze and sky. Haze fades what lies far beyond the point the camera turns about (HAZE_FROM to
   HAZE_TO times its distance from it) toward the sky's horizon, at most HAZE_MOST; nothing nearer
   than HAZE_FROM times that distance changes colour. The sky lightens the backdrop toward the
   horizon where the view looks along it, and leaves a view looking down as it was.

   The ground's light. The relief is lit from several directions (Mark 1992, multidirectional
   oblique weighting): suns at 45 degrees up from the south-west, west, north-west and north, each
   weighted by how squarely it lights across the slope's aspect, so ridges of every trend show,
   not only those square to one sun.

   Bodies drawn from cells. A deposit body is a set of model cells; ``contour`` draws its
   surface contoured between the cells' centres as it is recorded, ``blocky`` on the cells' outer
   faces, flat lit, ``smooth`` on the same faces lit with their normals smoothed over the faces
   round them (SMOOTH_PASSES), and ``full`` (display only) moves the faces' corners toward their
   neighbours (Taubin's smoothing, which does not shrink the body) but never more than half a
   cell from where they were. */
const SceneLook = (() => {
    type Bodies = "contour" | "blocky" | "smooth" | "full";
    type Look = {soft: boolean; occlusion: boolean; rim: boolean; order: boolean; haze: boolean; groundLight: boolean; hiddenLines: boolean; tubes: boolean; bodies: Bodies};
    // Bodies open contoured between their cells' centres, the surface the body is recorded by,
    // which reads as the body's shape (the owner's request of 9 December 2026, where the cells'
    // faces, smooth-lit, read as blocks).
    const DEFAULTS: Look = {soft: true, occlusion: true, rim: true, order: true, haze: true, groundLight: true, hiddenLines: true, tubes: true, bodies: "contour"};
    /** The switches under Display, in their order: the control's id, the setting, its words. */
    const SWITCHES: {id: string; key: Exclude<keyof Look, "bodies">; label: string}[] = [
        {id: "look-soft", key: "soft", label: "Soft light"},
        {id: "look-ao", key: "occlusion", label: "Shade the hollows"},
        {id: "look-rim", key: "rim", label: "Firmer rims on see-through shells"},
        {id: "look-oit", key: "order", label: "Nearer see-through shell in front"},
        {id: "look-haze", key: "haze", label: "Haze and sky"},
        {id: "look-ground-light", key: "groundLight", label: "Light the ground from several sides"},
        {id: "look-hidden-lines", key: "hiddenLines", label: "Dash hidden lines"},
        {id: "look-tubes", key: "tubes", label: "Lit tubes for holes close up"},
    ];
    const BODY_CHOICES: {value: Bodies; label: string}[] = [
        {value: "contour", label: "Contoured between cell centres"},
        {value: "blocky", label: "Blocky, on the cells' faces"},
        {value: "smooth", label: "Smooth-lit, on the cells' faces"},
        {value: "full", label: "Fully smoothed (display only)"},
    ];
    const LIGHT = {hard: {key: 0.5, sky: 0.55, ground: 0.3}, soft: {key: 0.3, sky: 0.75, ground: 0.5}};
    const OCCLUSION = 0.35, SOFT_OCCLUSION = 0.5;
    const ORDER_STEEPNESS = 12;
    const HAZE_FROM = 1.5, HAZE_TO = 6, HAZE_MOST = 0.35;
    // The horizon's colour: the backdrop's top lightened halfway toward Blueprint's light gray 3.
    const HORIZON_LIFT = 0.45, HORIZON: Colour = [0.863, 0.878, 0.898];
    const horizon = (top: Colour): Colour => [0, 1, 2].map(k => top[k] + (HORIZON[k] - top[k]) * HORIZON_LIFT) as Colour;
    const SMOOTH_PASSES = 3, FULL_ITERATIONS = 12, TAUBIN = [0.5, -0.53];

    /* GLSL. ``look`` (a uniform every material shares): x 1 for firmer rims, y the order's
       steepness (0 unordered), z 1 for haze and sky, w 1 for the ground's several suns;
       ``lookPivot`` the camera's distance from its pivot; ``lookHaze``: where the haze starts and is full
       (metres from the eye) and its most; ``lookHorizon`` the horizon's colour. */
    const GLSL = `uniform vec4 look;uniform vec3 lookHaze;uniform vec3 lookHorizon;uniform float lookPivot;
float rimAlpha(float a,vec3 n,vec3 toEye){if(look.x<.5)return a;float c=max(abs(dot(normalize(n),normalize(toEye))),.12);return 1.-pow(max(1.-a,0.),1./c);}
float orderWeight(float d,float a){float most=inversesqrt(max(1.-a,.05));return look.y>0.?clamp(exp(-look.y*(d/max(lookPivot,1e-6)-1.)),1./most,most):1.;}
vec3 hazed(vec3 rgb,float d){if(look.z<.5)return rgb;return mix(rgb,lookHorizon,lookHaze.z*smoothstep(lookHaze.x,lookHaze.y,d));}`;
    /** The shared uniforms' values for ``look`` with the camera ``pivot`` metres from the point
        it turns about. */
    function uniforms(look: Look, pivot: number, top: Colour) {
        return {look: [look.rim ? 1 : 0, look.order ? ORDER_STEEPNESS : 0, look.haze ? 1 : 0, look.groundLight ? 1 : 0], lookHaze: [HAZE_FROM * pivot, HAZE_TO * pivot, HAZE_MOST], lookHorizon: horizon(top), lookPivot: pivot};
    }
    // The relief's light from four suns (Mark 1992), each weighted by the square of the sine of
    // the angle between its azimuth and the slope's aspect, so a sun lighting across the slope
    // counts most; a flat cell takes the four alike. ``n`` the ground's normal (east, north, up).
    const SUNS = [225, 270, 315, 360].map(azimuth => { const a = azimuth * Math.PI / 180; return [Math.sin(a) * Math.SQRT1_2, Math.cos(a) * Math.SQRT1_2, Math.SQRT1_2]; });
    const GROUND_GLSL = `float groundSuns(vec3 n){n=normalize(n);float aspect=atan(n.x,n.y),total=0.,lit=0.;
${SUNS.map((s, k) => `{float w=pow(sin(aspect-${([225, 270, 315, 360][k] * Math.PI / 180).toFixed(6)}),2.)+.05;total+=w;lit+=w*max(dot(n,vec3(${s.map(v => v.toFixed(6)).join(",")})),0.);}`).join("\n")}
return lit/total;}`;
    // The sky: the backdrop's own gradient (scene_three) lightened toward the horizon colour
    // where the eye's ray runs near level, by how near (e-fold every 0.12 of the ray's rise).
    const SKY_GLSL = "vec3 skyAt(vec3 base,float rise){return look.z<.5?base:mix(base,lookHorizon,.55*exp(-abs(rise)/.12));}";

    /** A body's cells (``SceneBody.cell_mask``) as a closed surface on their faces, drawn as
        ``variant`` asks: its corners (east, north, RL), its triangles wound outward, and the
        normals each corner is lit by. */
    function cellBody(mask: {origin: number[]; cell: number; shape: number[]; held: string}, variant: Exclude<Bodies, "contour">) {
        const [nx, ny, nz] = mask.shape, c = mask.cell, bytes = Uint8Array.from(atob(mask.held), ch => ch.charCodeAt(0));
        const held = (i: number, j: number, k: number) => {
            if (i < 0 || j < 0 || k < 0 || i >= nx || j >= ny || k >= nz) return false;
            const bit = (k * ny + j) * nx + i;
            return (bytes[bit >> 3] >> (bit & 7) & 1) === 1;
        };
        // Each open face of a cell: the direction it faces and its four corners, counter-clockwise
        // seen from outside, as offsets of whole cells from the cell's lower corner.
        const FACES: [number[], number[][]][] = [
            [[-1, 0, 0], [[0, 0, 0], [0, 0, 1], [0, 1, 1], [0, 1, 0]]], [[1, 0, 0], [[1, 0, 0], [1, 1, 0], [1, 1, 1], [1, 0, 1]]],
            [[0, -1, 0], [[0, 0, 0], [1, 0, 0], [1, 0, 1], [0, 0, 1]]], [[0, 1, 0], [[0, 1, 0], [0, 1, 1], [1, 1, 1], [1, 1, 0]]],
            [[0, 0, -1], [[0, 0, 0], [0, 1, 0], [1, 1, 0], [1, 0, 0]]], [[0, 0, 1], [[0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]]],
        ];
        const flat = variant === "blocky", corners = new Map<number, number>(), positions: number[] = [], normals: number[] = [], faces: number[] = [];
        const corner = (i: number, j: number, k: number, facing: number[]) => {
            if (!flat) {
                const key = (k * (ny + 1) + j) * (nx + 1) + i, known = corners.get(key);
                if (known !== undefined) return known;
                corners.set(key, positions.length / 3);
            }
            positions.push(mask.origin[0] + i * c, mask.origin[1] + j * c, mask.origin[2] + k * c);
            normals.push(facing[0], facing[1], facing[2]);
            return positions.length / 3 - 1;
        };
        for (let k = 0; k < nz; k++) for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) {
            if (!held(i, j, k)) continue;
            for (const [facing, quad] of FACES) {
                if (held(i + facing[0], j + facing[1], k + facing[2])) continue;
                const [a, b, d, e] = quad.map(q => corner(i + q[0], j + q[1], k + q[2], facing));
                faces.push(a, b, d, a, d, e);
            }
        }
        let v = new Float64Array(positions);
        if (variant === "full") v = taubin(v, faces, c / 2);
        const lit = flat ? new Float32Array(normals) : SceneShading.smoothNormals(v, faces, SMOOTH_PASSES);
        return {positions: v, faces: new Uint32Array(faces), normals: lit};
    }
    /** ``positions`` smoothed over the corners each shares a triangle with (Taubin 1995, a step
        ``TAUBIN[0]`` toward their mean and one ``TAUBIN[1]`` back, FULL_ITERATIONS times), each
        corner kept within ``most`` metres of where it was. */
    function taubin(positions: Float64Array, faces: ArrayLike<number>, most: number) {
        const count = positions.length / 3, near: Set<number>[] = Array.from({length: count}, () => new Set());
        for (let f = 0; f < faces.length; f += 3) for (let s = 0; s < 3; s++) { const a = faces[f + s], b = faces[f + (s + 1) % 3]; near[a].add(b); near[b].add(a); }
        let v = positions.slice();
        const limit = most * (1 - 1e-6);
        for (let pass = 0; pass < 2 * FULL_ITERATIONS; pass++) {
            const step = TAUBIN[pass % 2], next = v.slice();
            for (let p = 0; p < count; p++) {
                if (!near[p].size) continue;
                const mean = [0, 0, 0];
                for (const q of near[p]) for (let k = 0; k < 3; k++) mean[k] += v[3 * q + k] / near[p].size;
                const moved = [0, 1, 2].map(k => v[3 * p + k] + step * (mean[k] - v[3 * p + k]) - positions[3 * p + k]), length = Math.hypot(...moved), scale = length > limit ? limit / length : 1;
                for (let k = 0; k < 3; k++) next[3 * p + k] = positions[3 * p + k] + moved[k] * scale;
            }
            v = next;
        }
        return v;
    }
    return {DEFAULTS, SWITCHES, BODY_CHOICES, LIGHT, OCCLUSION, SOFT_OCCLUSION, ORDER_STEEPNESS, HAZE_FROM, HAZE_TO, HAZE_MOST, SMOOTH_PASSES,
        GLSL, GROUND_GLSL, SKY_GLSL, uniforms, horizon, cellBody, taubin};
})();
