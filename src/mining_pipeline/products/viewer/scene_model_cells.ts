// scene_model_cells.js is generated from scene_model_cells.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* A 3-D model's own cells as the view carries them (scene_model_cells.py), read the first time the
   reader asks for a section or a volume of the model and kept while the page is open: the octree
   of the model's mesh, each cell at its own size with its value and what the view's solids judge
   of it (FLAG), which the page reads and never works out.

   A section or a volume draws each cell as it is (the view's drawing standard, the owner's
   decisions of 9 December 2026): a point takes the value of the cell holding it, found by
   walking down the octree from its root cell, and nothing is drawn between cells' centres. The
   graphics card draws a section by GLSL (MODEL_GLSL), and valueAt is its twin, which the
   pointer's reading and the tests read. A point whose own cell holds no value stays blank.

   A section is drawn over the cells the packages draw a model over (FLAG.section: every cell
   holding a value in its run's footprint above its core depth, whatever its depth of
   investigation), up to the ground the view draws and not above it; sectionAt is its twin. */
const SceneModelCells = (() => {
    const LEAF = 0, SPLIT = 1;
    // A cell's flags (scene_model_cells.FLAG_*): it holds a value; it is inside what the view's
    // solids hold; it is held by every limit but the depth of investigation; its index of the
    // depth of investigation is at most its inversion's level; a section draws it.
    const FLAG = {value: 1, inside: 2, beyond: 4, resolved: 8, section: 16} as const;
    // The octree as the page walks it: one integer a node, the root cells first (easting
    // fastest, then northing, then elevation), each split cell's eight children together after
    // them, easting fastest. A node holds the first of its children where it is split, a cell
    // as -(cell + 2), and EMPTY where no cell is.
    const EMPTY = -1;
    // The width of the textures the graphics card reads the cells from, each a row after the
    // other: WebGL 2 promises at least 2048 a side.
    const TEXTURE_WIDTH = 2048;

    type Cells = {
        model: SceneModel; count: number; finest: number; roots: [number, number, number]; depth: number;
        /** The octree's lowest corner, scene-relative. */
        origin: Vec3;
        /** Each cell's lowest corner in finest sides from the origin, and how many times its side
            doubles the finest. */
        low: Int32Array; level: Uint8Array;
        /** Each cell's centre (scene-relative), its value as the model holds it and its flags. */
        centre: Float64Array; values: Float32Array; flags: Uint8Array;
        nodes: Int32Array;
        gpu: SceneModelGpu | null;
    };

    const loaded = new Map<string, Promise<Cells>>();
    /** A model's cells, read once (from the page or the file beside it) and kept. */
    function load(model: SceneModel, origin: ArrayLike<number>) {
        let pending = loaded.get(model.key);
        if (!pending) {
            pending = decode(model, origin);
            loaded.set(model.key, pending);
            pending.catch(() => loaded.delete(model.key));
        }
        return pending;
    }

    async function decode(model: SceneModel, O: ArrayLike<number>): Promise<Cells> {
        const record = "scene_asset" in model.cells ? await SceneAssets.load<SceneModelCellsRecord>(model.cells) : model.cells;
        const [tree, valueBytes, flags] = await Promise.all([record.tree, record.values, record.flags].map(text => SceneAssets.inflate(text)));
        const count = record.count, [nx, ny, nz] = record.roots, depth = record.depth;
        if (valueBytes.byteLength !== 4 * count || flags.length !== count) throw new Error("A model's cells do not hold one value and flag each");
        // The values are little-endian, as every browser's typed arrays are.
        const values = new Float32Array(valueBytes.buffer, valueBytes.byteOffset, count);
        const low = new Int32Array(3 * count), level = new Uint8Array(count);
        const roots = nx * ny * nz;
        let nodes = new Int32Array(roots + Math.ceil(count * 1.2) + 8), used = roots;
        // The octree is written depth first: the root cells easting fastest, then northing, then
        // elevation, and each split cell's eight children in the same order.
        const stack: number[] = [];
        for (let k = nz - 1; k >= 0; k--) for (let j = ny - 1; j >= 0; j--) for (let i = nx - 1; i >= 0; i--) stack.push((k * ny + j) * nx + i, depth, i, j, k);
        let position = 0, cell = 0;
        while (stack.length) {
            const k = stack.pop()!, j = stack.pop()!, i = stack.pop()!, lv = stack.pop()!, slot = stack.pop()!;
            const code = tree[position++];
            if (code === LEAF) {
                if (cell >= count) throw new Error("A model's octree holds more cells than its values");
                low[3 * cell] = i << lv; low[3 * cell + 1] = j << lv; low[3 * cell + 2] = k << lv; level[cell] = lv;
                nodes[slot] = -(cell + 2); cell++;
            } else if (code === SPLIT) {
                if (used + 8 > nodes.length) { const grown = new Int32Array(nodes.length * 2); grown.set(nodes); nodes = grown; }
                const first = used; used += 8;
                nodes[slot] = first;
                for (let child = 7; child >= 0; child--) {
                    const dx = child & 1, dy = (child >> 1) & 1, dz = child >> 2;
                    stack.push(first + child, lv - 1, 2 * i + dx, 2 * j + dy, 2 * k + dz);
                }
            } else nodes[slot] = EMPTY;
        }
        if (cell !== count || position !== tree.length) throw new Error("A model's octree does not match its cells");
        const origin: Vec3 = [record.origin[0] - O[0], record.origin[1] - O[1], record.origin[2] - O[2]];
        const centre = new Float64Array(3 * count);
        for (let c = 0; c < count; c++) {
            const half = 2 ** level[c] / 2;
            for (let a = 0; a < 3; a++) centre[3 * c + a] = origin[a] + (low[3 * c + a] + half) * record.finest_m;
        }
        return {model, count, finest: record.finest_m, roots: [nx, ny, nz], depth, origin, low, level, centre, values, flags, nodes: nodes.subarray(0, used), gpu: null};
    }

    /** The cell holding a point (scene-relative, in true metres), or -1 where no cell does: the
        point lies in a cell from its lowest corner up to, not on, its highest. */
    function locate(m: Cells, p: ArrayLike<number>) {
        const f = [0, 1, 2].map(a => Math.floor((p[a] - m.origin[a]) / m.finest));
        return locateFinest(m, f[0], f[1], f[2]);
    }
    function locateFinest(m: Cells, x: number, y: number, z: number) {
        const span = 2 ** m.depth;
        if (x < 0 || y < 0 || z < 0 || x >= m.roots[0] * span || y >= m.roots[1] * span || z >= m.roots[2] * span) return -1;
        let lv = m.depth, v = m.nodes[(Math.floor(z / span) * m.roots[1] + Math.floor(y / span)) * m.roots[0] + Math.floor(x / span)];
        while (v >= 0) { lv--; v = m.nodes[v + ((x >> lv) & 1) + 2 * ((y >> lv) & 1) + 4 * ((z >> lv) & 1)]; }
        return v === EMPTY ? -1 : -v - 2;
    }

    /** The model's value at a point (scene-relative): its own cell's, as the graphics card draws
        it (MODEL_GLSL), or null where that cell holds no value or no cell holds the point. */
    function valueAt(m: Cells, p: ArrayLike<number>) {
        const own = locate(m, p);
        return own < 0 || !(m.flags[own] & FLAG.value) ? null : m.values[own];
    }

    /** What a section draws at a point (scene-relative) under the view's ground at ``ground``
        (scene-relative; null where the view draws none): null above the ground, below the
        model's core depth under it or where its own cell is not one a section draws, else the
        cell's value and the cell, whose flags say whether it lies inside the depth of
        investigation. The GLSL twin is the section's own (scene_section.ts). */
    function sectionAt(m: Cells, p: ArrayLike<number>, ground: number | null): {value: number; cell: number} | null {
        if (ground !== null && (p[2] > ground || m.model.core_depth_m != null && p[2] < ground - m.model.core_depth_m)) return null;
        const own = locate(m, p);
        if (own < 0 || !(m.flags[own] & FLAG.value) || !(m.flags[own] & FLAG.section)) return null;
        return {value: m.values[own], cell: own};
    }

    /** What the graphics card reads a model's cells from (MODEL_GLSL), each array a texture
        TEXTURE_WIDTH wide: each cell's centre (scene-relative) and value, its level and flags,
        and the octree's nodes. */
    function gpu(m: Cells): SceneModelGpu {
        if (m.gpu) return m.gpu;
        const n = m.count, cellF = new Float32Array(4 * n), cellI = new Int32Array(4 * n);
        for (let c = 0; c < n; c++) {
            cellF.set([m.centre[3 * c], m.centre[3 * c + 1], m.centre[3 * c + 2], m.flags[c] & FLAG.value ? m.values[c] : 0], 4 * c);
            cellI[4 * c] = m.level[c]; cellI[4 * c + 1] = m.flags[c];
        }
        m.gpu = {cellF, cellI, nodes: m.nodes, width: TEXTURE_WIDTH};
        return m.gpu;
    }

    /* The GLSL twin of locate and valueAt. ``cellF``, ``cellI`` and ``cellNodes`` are gpu's
       arrays as textures, ``tree`` the octree's lowest corner (scene-relative) and finest side,
       ``treeRoots`` its root cells along each axis and ``treeDepth`` how often a root cell may
       split. modelCell gives the cell holding a point or -1; modelValue a cell's value, and
       whether it holds one. */
    const MODEL_GLSL = `uniform highp sampler2D cellF;uniform highp isampler2D cellI;uniform highp isampler2D cellNodes;
uniform vec4 tree;uniform ivec3 treeRoots;uniform int treeDepth;
ivec2 texel(int i){return ivec2(i%${TEXTURE_WIDTH},i/${TEXTURE_WIDTH});}
int modelCell(vec3 p){ivec3 f=ivec3(floor((p-tree.xyz)/tree.w));ivec3 span=treeRoots<<treeDepth;
 if(any(lessThan(f,ivec3(0)))||any(greaterThanEqual(f,span)))return -1;
 int lv=treeDepth;ivec3 r=f>>lv;int v=texelFetch(cellNodes,texel((r.z*treeRoots.y+r.y)*treeRoots.x+r.x),0).r;
 for(int k=0;k<24;k++){if(v<0)break;lv--;ivec3 b=(f>>lv)&1;v=texelFetch(cellNodes,texel(v+b.x+2*b.y+4*b.z),0).r;}
 return v==${EMPTY}?-1:-v-2;}
int modelFlags(int cell){return cell<0?0:texelFetch(cellI,texel(cell),0).g;}
vec2 modelValue(int cell){return (modelFlags(cell)&${FLAG.value})==0?vec2(0.):vec2(texelFetch(cellF,texel(cell),0).w,1.);}`;

    /** A model's name as the page lists it: its quantity, and the area and method its shells
        name, else its scope. */
    function title(model: SceneModel, shells: SceneBody[]) {
        const shell = shells.find(body => body.scope === model.scope && String(body.quantity || "").toLowerCase() === model.quantity);
        const where = [shell?.scope_area, shell?.scope_method].filter(Boolean).map(text => SceneI18n.t(text!)).join(" · ");
        return `${SceneInspection.quantity(model.quantity)} · ${where || model.scope}`;
    }
    /** How a section or a volume of a model colours its values: on the model's own stretch
        (``stretched``, where its record carries one), in its palette's full colour
        (color_ramps.colourize), else on its shells' fixed logarithmic scale in their colours
        (color_ramps.shell_scale_rgba). ``low`` and ``high`` are the limits, in log10 where
        ``log``; ``band`` the colours a value's place between them indexes; ``legend`` what the
        legend draws of a stretch. Null where the page holds no band for the shells' scale. */
    function colouring(model: SceneModel, scales: Record<string, ShellScaleLegend>, stretched: boolean): Colouring | null {
        const stretch = stretched ? model.stretch : undefined;
        if (stretch) {
            const log = stretch.normalization === "log";
            return {key: "stretch", band: SceneAssets.bytes(stretch.band), log,
                low: log ? Math.log10(stretch.minimum) : stretch.minimum, high: log ? Math.log10(stretch.maximum) : stretch.maximum, legend: stretch};
        }
        const scale = scales[model.scale];
        if (!scale?.band) return null;
        return {key: "shells", band: SceneAssets.bytes(scale.band), log: true,
 low: Math.log10(scale.minimum), high: Math.log10(scale.maximum), legend: null};
    }
    /** Where a value lies between a colouring's limits, 0 to 1, a value beyond either at that
        end: on a logarithmic one a value at or below nought at the low end, as
        color_ramps.shell_scale_positions places it. */
    function position(c: Colouring, value: number) {
        const at = c.log ? (value > 0 ? Math.log10(value) : -Infinity) : value;
        return Math.min(1, Math.max(0, (at - c.low) / (c.high - c.low)));
    }
    /** The colour a value takes on a colouring, as red, green and blue from 0 to 1. */
    function colourOf(c: Colouring, value: number): Colour {
        const at = 3 * Math.round(position(c, value) * (c.band.length / 3 - 1));
        return [c.band[at] / 255, c.band[at + 1] / 255, c.band[at + 2] / 255];
    }

    return {load, locate, valueAt, sectionAt, gpu, title, colouring, position, colourOf, FLAG, MODEL_GLSL, TEXTURE_WIDTH};
})();
