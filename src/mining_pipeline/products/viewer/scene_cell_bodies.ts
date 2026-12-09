// scene_cell_bodies.js is generated from scene_cell_bodies.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* How a deposit body drawn from its model cells is drawn: the choice Bodies from cells, under
   Display. A deposit body is a set of model cells (its record's ``cell_mask``); ``contour``, the
   choice the page opens with, draws the surface its record holds, contoured between the cells'
   centres, which reads as the body's shape (the owner's request of 9 December 2026, where the
   cells' faces, smooth-lit, read as blocks); ``blocky`` draws it on the cells' outer faces, flat
   lit; ``smooth`` on the same faces lit with their normals smoothed over the faces round them
   (SMOOTH_PASSES); and ``full`` (display only) moves the faces' corners toward their neighbours
   (Taubin's smoothing, which does not shrink the body) but never more than half a cell from where
   they were. None changes a value or a body's extent: its details read its cells
   (``body_dimensions``) however it is drawn. */
const SceneCellBodies = (() => {
    type Bodies = "contour" | "blocky" | "smooth" | "full";
    const OPENING: Bodies = "contour";
    const CHOICES: {value: Bodies; label: string}[] = [
        {value: "contour", label: "Contoured between cell centres"},
        {value: "blocky", label: "Blocky, on the cells' faces"},
        {value: "smooth", label: "Smooth-lit, on the cells' faces"},
        {value: "full", label: "Fully smoothed (display only)"},
    ];
    const SMOOTH_PASSES = 3, FULL_ITERATIONS = 12, TAUBIN = [0.5, -0.53];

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
    return {OPENING, CHOICES, SMOOTH_PASSES, cellBody, taubin};
})();
