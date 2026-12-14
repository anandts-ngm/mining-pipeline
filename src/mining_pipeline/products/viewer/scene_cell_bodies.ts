// scene_cell_bodies.js is generated from scene_cell_bodies.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The model cells every body and shell of the view holds, as inverted: what its pieces, a line's
   crossings and its top are read from, and what it is drawn as while the reader asks for blocks
   (Show bodies as blocks; else the page draws the surface between the cells' centres its record
   carries, scene_solids.cell_surface, the owner's decision of 10 December 2026). Its record's
   ``cell_mask`` (scene_compose.cell_mask) holds one bit a cell for the cells it holds and one for
   those of them beyond its model's judged depth of investigation. As blocks, the cells inside
   are drawn as one closed solid, the outer faces of the inside cells; those beyond as the faces
   of the beyond cells that face no held cell, which the page draws faint over the solid. Its
   pieces are its cells joined through their faces, numbered as the pipeline numbers them
   (scene_solids.cell_pieces), so a piece picked here is the record's piece of the same place,
   and the surface's triangles of each piece come in that order. Positions are absolute: the
   licence's grid, in metres. */
const SceneCellBodies = (() => {
    /** A body's cells once inflated: the lower corner of their box, the cell's side, the cells
        along x, y and z, and the held and beyond bits, bit (k × ny + j) × nx + i. */
    type Cells = {origin: number[]; cell: number; nx: number; ny: number; nz: number; held: Uint8Array; beyond: Uint8Array | null};
    /** Faces drawn: the corners (east, north, RL, absolute) and triangles, wound outward. */
    type Shape = {positions: Float64Array; faces: Uint32Array};

    const bit = (bits: Uint8Array, n: number) => (bits[n >> 3] >> (n & 7) & 1) === 1;

    /** A record's cells, inflated by the browser's own zlib. */
    async function read(mask: SceneCellMask): Promise<Cells> {
        const [nx, ny, nz] = mask.shape, count = nx * ny * nz, bytes = Math.ceil(count / 8);
        const held = await SceneAssets.inflate(mask.held), beyond = mask.beyond ? await SceneAssets.inflate(mask.beyond) : null;
        if (held.length < bytes || (beyond && beyond.length < bytes)) throw new Error("A body's cells hold fewer bits than its shape");
        return {origin: mask.origin, cell: mask.cell, nx, ny, nz, held, beyond};
    }
    const holds = (c: Cells, i: number, j: number, k: number) => i >= 0 && j >= 0 && k >= 0 && i < c.nx && j < c.ny && k < c.nz && bit(c.held, (k * c.ny + j) * c.nx + i);
    const beyondAt = (c: Cells, n: number) => !!c.beyond && bit(c.beyond, n);

    // Each face of a cell: the direction it faces and its four corners, counter-clockwise seen
    // from outside, as offsets of whole cells from the cell's lower corner.
    const FACES: [number[], number[][]][] = [
        [[-1, 0, 0], [[0, 0, 0], [0, 0, 1], [0, 1, 1], [0, 1, 0]]], [[1, 0, 0], [[1, 0, 0], [1, 1, 0], [1, 1, 1], [1, 0, 1]]],
        [[0, -1, 0], [[0, 0, 0], [1, 0, 0], [1, 0, 1], [0, 0, 1]]], [[0, 1, 0], [[0, 1, 0], [0, 1, 1], [1, 1, 1], [1, 1, 0]]],
        [[0, 0, -1], [[0, 0, 0], [0, 1, 0], [1, 1, 0], [1, 0, 0]]], [[0, 0, 1], [[0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]]],
    ];
    /** The faces of the cells ``member`` takes whose neighbour across the face ``open`` takes as
        open (beyond the box or not held). Corners are shared within the shape, so its faces join
        and a halo or an outline pushed out along its corners' normals stays closed. */
    function faces(c: Cells, member: (n: number) => boolean, open: (i: number, j: number, k: number) => boolean): Shape | null {
        const corners = new Map<number, number>(), positions: number[] = [], out: number[] = [];
        const corner = (i: number, j: number, k: number) => {
            const key = (k * (c.ny + 1) + j) * (c.nx + 1) + i, known = corners.get(key);
            if (known !== undefined) return known;
            corners.set(key, positions.length / 3);
            positions.push(c.origin[0] + i * c.cell, c.origin[1] + j * c.cell, c.origin[2] + k * c.cell);
            return positions.length / 3 - 1;
        };
        for (let k = 0, n = 0; k < c.nz; k++) for (let j = 0; j < c.ny; j++) for (let i = 0; i < c.nx; i++, n++) {
            if (!member(n)) continue;
            for (const [facing, quad] of FACES) {
                if (!open(i + facing[0], j + facing[1], k + facing[2])) continue;
                const [a, b, d, e] = quad.map(q => corner(i + q[0], j + q[1], k + q[2]));
                out.push(a, b, d, a, d, e);
            }
        }
        return out.length ? {positions: new Float64Array(positions), faces: new Uint32Array(out)} : null;
    }
    /** What is drawn of a body: its cells inside the depth of investigation as one closed solid,
        and its cells beyond it on the faces that face no held cell (the faces they share with
        the inside cells are the solid's). Either is null where the body has no such cell. */
    function surfaces(c: Cells) {
        const at = (i: number, j: number, k: number) => (k * c.ny + j) * c.nx + i;
        const inside = (n: number) => bit(c.held, n) && !beyondAt(c, n);
        return {
            inside: faces(c, inside, (i, j, k) => !holds(c, i, j, k) || beyondAt(c, at(i, j, k))),
            beyond: c.beyond ? faces(c, n => bit(c.held, n) && beyondAt(c, n), (i, j, k) => !holds(c, i, j, k)) : null,
        };
    }
    /** The box of the body's cells: west, south, lowest, east, north, highest. */
    function bounds(c: Cells) {
        const [x, y, z] = c.origin;
        return [x, y, z, x + c.nx * c.cell, y + c.ny * c.cell, z + c.nz * c.cell];
    }

    /** The body's pieces: each held cell's piece (-1 for a cell not held), the cells joined
        through their faces, numbered as scene_solids.cell_pieces numbers them: the piece of the
        most cells first, pieces of as many cells in the order of their first cell (x fastest,
        then y, then z), and how many cells each holds. */
    function pieces(c: Cells) {
        const total = c.nx * c.ny * c.nz, found = new Int32Array(total).fill(-1), counts: number[] = [], stack: number[] = [];
        for (let start = 0; start < total; start++) {
            if (found[start] >= 0 || !bit(c.held, start)) continue;
            const label = counts.length;
            let count = 0;
            found[start] = label; stack.push(start);
            while (stack.length) {
                const n = stack.pop()!, i = n % c.nx, j = Math.floor(n / c.nx) % c.ny, k = Math.floor(n / (c.nx * c.ny));
                count++;
                for (const [di, dj, dk] of FACES.map(f => f[0])) {
                    const a = i + di, b = j + dj, d = k + dk;
                    if (!holds(c, a, b, d)) continue;
                    const m = (d * c.ny + b) * c.nx + a;
                    if (found[m] < 0) { found[m] = label; stack.push(m); }
                }
            }
            counts.push(count);
        }
        // Labels are given in the order of each piece's first cell, so a stable sort by size keeps
        // pieces of as many cells in that order.
        const order = counts.map((_, k) => k).sort((a, b) => counts[b] - counts[a] || a - b), rank = new Int32Array(counts.length);
        order.forEach((label, k) => { rank[label] = k; });
        for (let n = 0; n < total; n++) if (found[n] >= 0) found[n] = rank[found[n]];
        return {labels: found, counts: order.map(label => counts[label])};
    }
    /** The held cell holding ``point`` (absolute metres), else the held cell nearest it within
        ``reach`` cells; null where none is. */
    function cellAt(c: Cells, point: ArrayLike<number>, reach = 2) {
        const f = [0, 1, 2].map(k => (point[k] - c.origin[k]) / c.cell), i0 = Math.floor(f[0]), j0 = Math.floor(f[1]), k0 = Math.floor(f[2]);
        let best: number | null = null, least = Infinity;
        for (let dk = -reach; dk <= reach; dk++) for (let dj = -reach; dj <= reach; dj++) for (let di = -reach; di <= reach; di++) {
            const i = i0 + di, j = j0 + dj, k = k0 + dk;
            if (!holds(c, i, j, k)) continue;
            const d = (i + 0.5 - f[0]) ** 2 + (j + 0.5 - f[1]) ** 2 + (k + 0.5 - f[2]) ** 2;
            if (d < least) { least = d; best = (k * c.ny + j) * c.nx + i; }
        }
        return best;
    }
    /** The outer faces of piece ``piece`` alone (its cells against every cell not of it). */
    function pieceSurface(c: Cells, labels: Int32Array, piece: number) {
        return faces(c, n => labels[n] === piece, (i, j, k) => !holds(c, i, j, k) || labels[(k * c.ny + j) * c.nx + i] !== piece);
    }
    /** A stretch of a line inside a body's held cells, in metres from the line's start, and its
        parts, nearest first, which add up to it: each a run of its cells beyond the model's judged
        depth of investigation (``beyond``, the record's beyond bit) or not. */
    type Stretch = {from: number; to: number; parts: {from: number; to: number; beyond: boolean}[]};
    /** A run along a line shorter than this, held or not, is no run: the walk steps one axis at
        a time, so a line passing through the edge or corner where cells meet visits a cell
        beside it for no length (or for the few nanometres rounding leaves), which would cut one
        stretch into two that touch or add one of no length. A display tolerance only: the
        sketch writes depths to the decimetre and draws far coarser. */
    const CONTACT_M = 1e-6;
    /** Where a line from ``start`` along the unit vector ``along`` (absolute metres) lies inside
        the body's held cells: its stretches, nearest first, a start inside a held cell starting
        one at 0, walked cell by cell (Amanatides and Woo, 1987). A cell holds the points from
        its lowest corner up to, not on, its highest, as ``cellAt`` and SceneModelCells.locate
        find a point's cell, so a line along a face lies in the cell above that face only, and
        one along the box's upper face in none of its cells. Where the line passes from cell to
        cell through an edge or a corner, the stretch goes on: a run shorter than CONTACT_M is
        neither a stretch nor a gap between two. */
    function crossings(c: Cells, start: ArrayLike<number>, along: ArrayLike<number>): Stretch[] {
        const low = c.origin, n = [c.nx, c.ny, c.nz], cell = [0, 0, 0], step = [0, 0, 0];
        // The stretch of the line inside the box (slab test); along an axis it does not move
        // along, it lies in the cells whose span holds its start, or in none.
        let enter = 0, leave = Infinity;
        for (let k = 0; k < 3; k++) {
            if (Math.abs(along[k]) < 1e-12) {
                cell[k] = Math.floor((start[k] - low[k]) / c.cell);
                if (cell[k] < 0 || cell[k] >= n[k]) return [];
                continue;
            }
            step[k] = along[k] > 0 ? 1 : -1;
            const a = (low[k] - start[k]) / along[k], b = (low[k] + n[k] * c.cell - start[k]) / along[k];
            enter = Math.max(enter, Math.min(a, b)); leave = Math.min(leave, Math.max(a, b));
        }
        if (!(enter < leave)) return [];
        // The cell the line enters along each axis it moves along: where it enters on a face
        // between two cells of that axis, the one it moves into.
        for (let k = 0; k < 3; k++) {
            if (!step[k]) continue;
            const f = (start[k] + along[k] * enter - low[k]) / c.cell;
            cell[k] = Math.min(n[k] - 1, Math.max(0, step[k] > 0 ? Math.floor(f) : Math.ceil(f) - 1));
        }
        const next = [0, 1, 2].map(k => step[k] === 0 ? Infinity : (low[k] + (cell[k] + (step[k] > 0 ? 1 : 0)) * c.cell - start[k]) / along[k]);
        const delta = [0, 1, 2].map(k => step[k] === 0 ? Infinity : c.cell / Math.abs(along[k]));
        // Where the line passes from one kind of cell to another, as [distance, kind]: 0 not
        // held, 1 held, 2 held and beyond the depth of investigation; not held before the first.
        const changes: [number, number][] = [];
        const kindAt = (t: number, kind: number) => {
            const last = changes.at(-1);
            if ((last?.[1] ?? 0) === kind) return;
            if (last && t - last[0] < CONTACT_M) {
                changes.pop();
                if ((changes.at(-1)?.[1] ?? 0) !== kind) changes.push([last[0], kind]);
            } else changes.push([t, kind]);
        };
        let t = enter;
        for (;;) {
            const at = (cell[2] * c.ny + cell[1]) * c.nx + cell[0];
            kindAt(t, !bit(c.held, at) ? 0 : beyondAt(c, at) ? 2 : 1);
            const axis = next[0] <= next[1] && next[0] <= next[2] ? 0 : next[1] <= next[2] ? 1 : 2;
            t = next[axis];
            if (t >= leave) break;
            cell[axis] += step[axis]; next[axis] += delta[axis];
            if (cell[axis] < 0 || cell[axis] >= n[axis]) break;
        }
        kindAt(Math.min(t, leave), 0);
        const out: Stretch[] = [];
        changes.forEach(([from, kind], k) => {
            if (!kind) return;
            const part = {from, to: changes[k + 1][0], beyond: kind === 2}, open = out.at(-1);
            if (open && open.to === from) { open.parts.push(part); open.to = part.to; }
            else out.push({from, to: part.to, parts: [part]});
        });
        return out;
    }
    /** The middle of the top face of the held cell whose top lies least far below the ground
        (``ground``, the RL of the view's ground at an easting and northing), the point a dropper
        rises from; null where no top lies below the ground. Where several tops lie as shallow,
        to within TIE_M (a flat top under flat ground), the one nearest their middle, so the
        dropper rises from the middle of the body's top rather than its corner. */
    const TIE_M = 0.001;
    function top(c: Cells, ground: (east: number, north: number) => number) {
        const tops: number[][] = [];
        let least = Infinity;
        for (let j = 0; j < c.ny; j++) for (let i = 0; i < c.nx; i++) for (let k = c.nz - 1; k >= 0; k--) {
            if (!holds(c, i, j, k)) continue;
            const e = c.origin[0] + (i + 0.5) * c.cell, n = c.origin[1] + (j + 0.5) * c.cell, z = c.origin[2] + (k + 1) * c.cell, below = ground(e, n) - z;
            if (below > 0) { tops.push([e, n, z, below]); least = Math.min(least, below); }
            break;
        }
        const level = tops.filter(t => t[3] <= least + TIE_M);
        if (!level.length) return null;
        const middle = [0, 1].map(a => level.reduce((sum, t) => sum + t[a], 0) / level.length);
        let best = level[0], nearest = Infinity;
        for (const t of level) { const far = Math.hypot(t[0] - middle[0], t[1] - middle[1]); if (far < nearest) { nearest = far; best = t; } }
        return [best[0], best[1], best[2]] as [number, number, number];
    }
    return {read, surfaces, bounds, pieces, cellAt, pieceSurface, crossings, top, CONTACT_M};
})();
