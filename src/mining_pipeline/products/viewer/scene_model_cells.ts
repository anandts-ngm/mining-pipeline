// scene_model_cells.js is generated from scene_model_cells.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* A 3-D model's own cells as the view carries them (scene_model_cells.py), read the first time the
   reader asks for a section or a volume of the model and kept while the page is open: the octree
   of the model's mesh, each cell at its own size with its value, what the view's solids judge of
   it (FLAG) and its tent between centres, which the page reads and never works out.

   A section is drawn between the centres of the cells by the packages' rule
   (section_interpolation.between): each cell holding a value stands for a tent over its centre,
   falling linearly along each axis to nought at the centres of the cells across its faces, cut
   down by the tents of the smaller cells on its edges and corners, and a point is the mean of
   the values of the cells whose tents stand over it, weighed by their heights there, each model
   among its own cells. A tent stands only over its cell and the cells touching it, so a point is
   weighed among the cell holding it and the cells touching that cell. The graphics card draws a
   section by GLSL, and valueAt is its twin, which the pointer's reading and the tests read: both
   find the cell holding a point by walking down the octree from its root cell, and weigh the
   same cells by the same tents. A point whose own cell holds no value stays blank, and a
   resistivity is weighed in log10, as the packages weigh it.

   A section is drawn over the cells the packages draw a model over (FLAG.section: every cell
   holding a value in its run's footprint above its core depth, whatever its depth of
   investigation), up to the ground the view draws and not above it, each column's uppermost
   cell carried up to the ground as the packages carry it (section_interpolation.up_to_ground);
   sectionAt is the rule's twin. */
const SceneModelCells = (() => {
    const LEAF = 0, SPLIT = 1;
    // A cell's flags (scene_model_cells.FLAG_*): it holds a value the section weighs; it is
    // inside what the view's solids hold; it is held by every limit but the depth of
    // investigation; its index of the depth of investigation is at most its inversion's level;
    // a section draws it.
    const FLAG = {value: 1, inside: 2, beyond: 4, resolved: 8, section: 16} as const;
    // How far below a point under the ground, in steps of half the finest cell's side, a section
    // looks for the uppermost cell of its column to carry up to the ground: a model's surface
    // follows the terrain in steps of its cells, so the gap is about a cell, and four of the
    // finest cells' sides leave room for a mesh built on a terrain a cell or two below the
    // view's. A point no cell reaches within it stays blank.
    const CARRY_STEPS = 8;
    // A section carries a column's uppermost cell up to the ground as drawn this share of the
    // cell's side below its top face, inside the cell.
    const BELOW_TOP = 1e-3;
    // A tent's reach is carried in eighths of its cell's side (scene_model_cells.REACH_EIGHTHS).
    const REACH_EIGHTHS = 8;
    // A point this close to its cell's centre, in a share of its tent's reach, takes the cell's
    // value exactly (section_interpolation.AT_CENTRE).
    const AT_CENTRE = 1e-9;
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
        /** Each cell's centre (scene-relative), its value as the model holds it and as it is
            weighed (log10 for a resistivity; NaN where it holds none), its flags, and its tent's
            reach in eighths of its side, below its centre along each axis and then above. */
        centre: Float64Array; values: Float32Array; weighed: Float64Array; flags: Uint8Array; reach: Uint8Array;
        /** Each cell's depth-of-investigation index, and the level it is judged at. On a page
            written before the cells carried it, 0 where the cell is resolved and 1 where it is
            not, judged at a half. */
        doi: Float32Array; doiLevel: number;
        /** The cells whose tents cut each cell's: from cutStart[i] to cutStart[i + 1] in cuts. */
        cutStart: Int32Array; cuts: Int32Array;
        nodes: Int32Array;
        /** The cells touching each held cell (lists), worked out the first time a section asks. */
        touching: Map<number, Int32Array>;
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
        const [tree, valueBytes, flags, reach, cutBytes, doiBytes] = await Promise.all([record.tree, record.values, record.flags, record.reach, record.cuts].map(text => SceneValueDrape.inflate(text)).concat(record.doi ? SceneValueDrape.inflate(record.doi) : Promise.resolve(new Uint8Array(0))));
        const count = record.count, [nx, ny, nz] = record.roots, depth = record.depth;
        if (valueBytes.byteLength !== 4 * count || flags.length !== count || reach.length !== 6 * count || cutBytes.byteLength % 8 || record.doi && doiBytes.byteLength !== 4 * count) {
            throw new Error("A model's cells do not hold one value, flag and tent each");
        }
        // The arrays are little-endian, as every browser's typed arrays are.
        const values = new Float32Array(valueBytes.buffer, valueBytes.byteOffset, count);
        const pairs = new Uint32Array(cutBytes.buffer, cutBytes.byteOffset, cutBytes.byteLength / 4);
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
        const centre = new Float64Array(3 * count), weighed = new Float64Array(count);
        for (let c = 0; c < count; c++) {
            const half = 2 ** level[c] / 2;
            for (let a = 0; a < 3; a++) centre[3 * c + a] = origin[a] + (low[3 * c + a] + half) * record.finest_m;
            const v = values[c];
            weighed[c] = !(flags[c] & FLAG.value) ? NaN : model.log ? Math.log10(v) : v;
        }
        const doi = record.doi ? new Float32Array(doiBytes.buffer, doiBytes.byteOffset, count) : Float32Array.from(flags, f => f & FLAG.resolved ? 0 : 1);
        const doiLevel = record.doi && model.doi_level !== undefined ? model.doi_level : 0.5;
        const cutStart = new Int32Array(count + 1), cuts = new Int32Array(pairs.length / 2);
        for (let p = 0; p < pairs.length; p += 2) cutStart[pairs[p] + 1]++;
        for (let c = 0; c < count; c++) cutStart[c + 1] += cutStart[c];
        // The pairs are sorted by the cell whose tent is cut.
        for (let p = 0; p < pairs.length; p += 2) cuts[p / 2] = pairs[p + 1];
        return {model, count, finest: record.finest_m, roots: [nx, ny, nz], depth, origin, low, level, centre, values, weighed,
            flags, reach, doi, doiLevel, cutStart, cuts, nodes: nodes.subarray(0, used), touching: new Map(), gpu: null};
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

    /** The cells touching a cell: each cell its faces, edges or corners meet. A cell touching it
        is at least half its side (an inversion's octree changes size by at most half from one
        cell to the next), so a point a quarter of the cell's side beyond it, at a quarter and
        three quarters of its side along the other axes, lies in each. */
    function touching(m: Cells, cell: number) {
        let found = m.touching.get(cell);
        if (found) return found;
        const s = 2 ** m.level[cell], quarter = s / 4, at = [-quarter, quarter, 3 * quarter, s + quarter], seen = new Set<number>();
        const [x, y, z] = [m.low[3 * cell], m.low[3 * cell + 1], m.low[3 * cell + 2]];
        for (const dz of at) for (const dy of at) for (const dx of at) {
            if (dx > 0 && dx < s && dy > 0 && dy < s && dz > 0 && dz < s) continue;
            const other = locateFinest(m, Math.floor(x + dx), Math.floor(y + dy), Math.floor(z + dz));
            if (other >= 0 && other !== cell) seen.add(other);
        }
        found = Int32Array.from([...seen].sort((a, b) => a - b));
        m.touching.set(cell, found);
        return found;
    }

    /** The height of a cell's tent over a point, before any cut. */
    function tent(m: Cells, cell: number, p: ArrayLike<number>) {
        const side = m.finest * 2 ** m.level[cell] / REACH_EIGHTHS;
        let height = 1;
        for (let a = 0; a < 3; a++) {
            const offset = p[a] - m.centre[3 * cell + a], reach = m.reach[6 * cell + (offset < 0 ? a : 3 + a)] * side;
            height *= Math.max(1 - Math.abs(offset) / reach, 0);
        }
        return height;
    }

    /** The model drawn at a point (scene-relative), between the centres of its cells: what the
        graphics card draws there (MODEL_GLSL), or null where the cell holding it holds no value
        or none does. */
    function valueAt(m: Cells, p: ArrayLike<number>) {
        const own = locate(m, p);
        if (own < 0 || !(m.flags[own] & FLAG.value)) return null;
        let total = 0, sum = 0;
        for (const cell of [own, ...touching(m, own)]) {
            let height = tent(m, cell, p);
            if (height <= 0) continue;
            for (let k = m.cutStart[cell]; k < m.cutStart[cell + 1]; k++) height *= 1 - tent(m, m.cuts[k], p);
            if (height <= 0 || !(m.flags[cell] & FLAG.value)) continue;
            total += height; sum += height * m.weighed[cell];
        }
        const side = m.finest * 2 ** m.level[own] / REACH_EIGHTHS;
        // At a cell's centre only its own tent stands, so the centre takes its value as recorded.
        if ([0, 1, 2].every(a => Math.abs(p[a] - m.centre[3 * own + a]) <= AT_CENTRE * m.reach[6 * own + a] * side)) return m.values[own];
        if (!(total > 0)) return null;
        return m.model.log ? 10 ** (sum / total) : sum / total;
    }

    /** What a section draws at a point (scene-relative) under the view's ground at ``ground``
        (scene-relative; null where the view draws none): null above the ground, below the
        model's core depth under it or where it draws nothing, else the value drawn and the cell it is read in, whose flags say whether
        it lies inside the depth of investigation. A point in a cell a section draws is drawn
        between centres (valueAt). A point under the ground in a cell holding no value, the air
        an inversion's mesh keeps above its own surface, takes the drawing at the top of the
        first cell below it that holds one, where a section draws that cell, as the packages
        carry each column's uppermost cell up to the ground (section_interpolation.up_to_ground);
        with no ground there is nothing to carry it up to. The GLSL twin is the section's own
        (scene_section.ts). */
    function sectionAt(m: Cells, p: ArrayLike<number>, ground: number | null): {value: number; cell: number} | null {
        if (ground !== null && (p[2] > ground || m.model.core_depth_m != null && p[2] < ground - m.model.core_depth_m)) return null;
        const own = locate(m, p);
        if (own >= 0 && m.flags[own] & FLAG.value) {
            if (!(m.flags[own] & FLAG.section)) return null;
            const value = valueAt(m, p);
            return value === null ? null : {value, cell: own};
        }
        if (ground === null) return null;
        for (let k = 1; k <= CARRY_STEPS; k++) {
            const cell = locate(m, [p[0], p[1], p[2] - k * m.finest / 2]);
            if (cell < 0 || !(m.flags[cell] & FLAG.value)) continue;
            if (!(m.flags[cell] & FLAG.section)) return null;
            const side = m.finest * 2 ** m.level[cell], value = valueAt(m, [p[0], p[1], m.centre[3 * cell + 2] + side / 2 - BELOW_TOP * side]);
            return value === null ? null : {value, cell};
        }
        return null;
    }

    /** How far along the unit direction ``dir`` a ray from ``p`` (inside cell ``c``) leaves it. */
    function exitAlong(m: Cells, c: number, p: ArrayLike<number>, dir: ArrayLike<number>) {
        const side = m.finest * 2 ** m.level[c];
        let t = Infinity;
        for (let a = 0; a < 3; a++) {
            if (Math.abs(dir[a]) < 1e-12) continue;
            const low = m.centre[3 * c + a] - side / 2;
            t = Math.min(t, ((dir[a] > 0 ? low + side : low) - p[a]) / dir[a]);
        }
        return Math.max(t, 0);
    }
    /** How far down a section's column, along ``down`` from the ground at ``top``, its depth
        of investigation lies by the packages' rule (ip_section_display.resolved_base): the base
        of the run of resolved cells reached from the ground down, the first resolved cell met
        starting it; nought where no resolved cell is met within ``reach``. The base is the face
        the column leaves the run's last cell through, where the packages' display grid puts it
        within half its step. */
    function resolvedDepth(m: Cells, top: ArrayLike<number>, down: ArrayLike<number>, reach: number) {
        const nudge = m.finest * 1e-4;
        let v = 0, base = 0, found = false;
        while (v < reach) {
            const q = [0, 1, 2].map(a => top[a] + (v + nudge) * down[a]), c = locate(m, q);
            const step = c < 0 ? m.finest / 2 : nudge + exitAlong(m, c, q, down);
            const resolved = c >= 0 && Number.isFinite(m.doi[c]) && m.doi[c] <= m.doiLevel;
            if (resolved) { found = true; base = v + step; } else if (found) break;
            v += step;
        }
        return found ? base : 0;
    }
    /** Each of ``values`` as the median of those whose ``positions`` (ascending, along a
        line) lie within ``halfWidth`` metres of its own, the twin of
        ip_section_display.running_median: NaN where its window holds no number. */
    function runningMedian(values: ArrayLike<number>, positions: ArrayLike<number>, halfWidth: number) {
        // The same tolerance as the packages' keeps a neighbour exactly halfWidth away inside.
        const reach = halfWidth + 1e-6, all = Array.from(values), out: number[] = [];
        for (let i = 0; i < all.length; i++) {
            const part = all.filter((value, k) => Math.abs(positions[k] - positions[i]) <= reach && Number.isFinite(value)).sort((a, b) => a - b), n = part.length;
            out.push(!n ? NaN : n % 2 ? part[(n - 1) / 2] : (part[n / 2 - 1] + part[n / 2]) / 2);
        }
        return out;
    }
    /** The model's DOI index on a depth or elevation slice as the IP 3-D package contours it
        (ip_package._draw_doi_edge): sampled at the nodes of the lattice of the finest cells'
        centres around (x, y), each at the height ``zOf`` gives the slice there, and linear
        between them as a contour of a grid is; null where a node lies in no cell a section
        draws or one without an index, where the package's contour is masked. */
    function doiIndexAt(m: Cells, x: number, y: number, zOf: (x: number, y: number) => number | null) {
        const f = m.finest, fx = (x - m.origin[0]) / f - 0.5, fy = (y - m.origin[1]) / f - 0.5, i = Math.floor(fx), j = Math.floor(fy);
        const at: number[] = [];
        for (const [di, dj] of [[0, 0], [1, 0], [0, 1], [1, 1]]) {
            const nx = m.origin[0] + (i + di + 0.5) * f, ny = m.origin[1] + (j + dj + 0.5) * f, nz = zOf(nx, ny);
            const c = nz === null ? -1 : locate(m, [nx, ny, nz]);
            if (c < 0 || !(m.flags[c] & FLAG.section) || !Number.isFinite(m.doi[c])) return null;
            at.push(m.doi[c]);
        }
        const tx = fx - i, ty = fy - j;
        return (at[0] * (1 - tx) + at[1] * tx) * (1 - ty) + (at[2] * (1 - tx) + at[3] * tx) * ty;
    }

    /** What the graphics card reads a model's cells from (MODEL_GLSL), each array a texture
        TEXTURE_WIDTH wide: each cell's centre (scene-relative) and the value it is weighed by;
        its level and tent's reaches (four bits each, the level first), its flags with the
        counts of the cells touching it and cutting its tent, where its list of touching cells
        starts and where its cutting cells' does; the octree's nodes; and the lists. Only a cell
        a section draws (FLAG.section) or the view holds (FLAG.inside, FLAG.beyond) is ever a
        point's own cell, so only those list the cells touching them. */
    function gpu(m: Cells): SceneModelGpu {
        if (m.gpu) return m.gpu;
        const n = m.count, cellF = new Float32Array(4 * n), cellI = new Int32Array(4 * n), lists: number[] = [];
        for (let c = 0; c < n; c++) {
            cellF.set([m.centre[3 * c], m.centre[3 * c + 1], m.centre[3 * c + 2], Number.isFinite(m.weighed[c]) ? m.weighed[c] : 0], 4 * c);
            let code = m.level[c];
            for (let a = 0; a < 6; a++) code |= m.reach[6 * c + a] << (4 + 4 * a);
            const near = m.flags[c] & (FLAG.section | FLAG.inside | FLAG.beyond) ? touching(m, c) : new Int32Array(0), cutCount = m.cutStart[c + 1] - m.cutStart[c];
            cellI[4 * c] = code; cellI[4 * c + 1] = m.flags[c] | near.length << 8 | cutCount << 16; cellI[4 * c + 2] = lists.length;
            for (const other of near) lists.push(other);
        }
        for (let c = 0; c < n; c++) {
            cellI[4 * c + 3] = lists.length;
            for (let k = m.cutStart[c]; k < m.cutStart[c + 1]; k++) lists.push(m.cuts[k]);
        }
        // The DOI index as the bits of its float32, which the graphics card reads back as they are.
        m.gpu = {cellF, cellI, nodes: m.nodes, lists: Int32Array.from(lists), doi: new Int32Array(Float32Array.from(m.doi).buffer), width: TEXTURE_WIDTH};
        return m.gpu;
    }

    /* The GLSL twin of locate and valueAt. ``cellF``, ``cellI``, ``cellNodes`` and ``cellLists``
       are gpu's arrays as textures, ``tree`` the octree's lowest corner (scene-relative) and
       finest side, ``treeRoots`` its root cells along each axis and ``treeDepth`` how often a
       root cell may split. modelCell gives the cell holding a point or -1; modelValue the value
       weighed between centres at a point in a cell, and whether there is one. */
    const MODEL_GLSL = `uniform highp sampler2D cellF;uniform highp isampler2D cellI;uniform highp isampler2D cellNodes;uniform highp isampler2D cellLists;
uniform vec4 tree;uniform ivec3 treeRoots;uniform int treeDepth;
ivec2 texel(int i){return ivec2(i%${TEXTURE_WIDTH},i/${TEXTURE_WIDTH});}
int modelCell(vec3 p){ivec3 f=ivec3(floor((p-tree.xyz)/tree.w));ivec3 span=treeRoots<<treeDepth;
 if(any(lessThan(f,ivec3(0)))||any(greaterThanEqual(f,span)))return -1;
 int lv=treeDepth;ivec3 r=f>>lv;int v=texelFetch(cellNodes,texel((r.z*treeRoots.y+r.y)*treeRoots.x+r.x),0).r;
 for(int k=0;k<24;k++){if(v<0)break;lv--;ivec3 b=(f>>lv)&1;v=texelFetch(cellNodes,texel(v+b.x+2*b.y+4*b.z),0).r;}
 return v==${EMPTY}?-1:-v-2;}
float modelTent(int cell,vec3 p){vec3 c=texelFetch(cellF,texel(cell),0).xyz;int code=texelFetch(cellI,texel(cell),0).r;
 float side=tree.w*float(1<<(code&15))/${REACH_EIGHTHS}.;vec3 o=p-c;float h=1.;
 for(int a=0;a<3;a++){int shift=o[a]<0.?4+4*a:16+4*a;h*=max(1.-abs(o[a])/(float((code>>shift)&15)*side),0.);}
 return h;}
vec2 modelValue(int own,vec3 p){ivec4 o=texelFetch(cellI,texel(own),0);if((o.g&${FLAG.value})==0)return vec2(0.);
 int near=(o.g>>8)&255;float total=0.,sum=0.;
 for(int k=-1;k<255;k++){if(k>=near)break;int cell=k<0?own:texelFetch(cellLists,texel(o.b+k),0).r;
  float h=modelTent(cell,p);if(h<=0.)continue;ivec4 c=texelFetch(cellI,texel(cell),0);int cuts=(c.g>>16)&255;
  for(int m=0;m<255;m++){if(m>=cuts)break;h*=1.-modelTent(texelFetch(cellLists,texel(c.a+m),0).r,p);}
  if(h<=0.||(c.g&${FLAG.value})==0)continue;total+=h;sum+=h*texelFetch(cellF,texel(cell),0).w;}
 return total>0.?vec2(sum/total,1.):vec2(0.);}`;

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
            return {key: "stretch", band: SceneValueDrape.bytes(stretch.band), log,
                low: log ? Math.log10(stretch.minimum) : stretch.minimum, high: log ? Math.log10(stretch.maximum) : stretch.maximum, legend: stretch};
        }
        const scale = scales[model.scale];
        if (!scale?.band) return null;
        return {key: "shells", band: SceneValueDrape.bytes(scale.band), log: true, low: Math.log10(scale.minimum), high: Math.log10(scale.maximum), legend: null};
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

    return {load, locate, touching, valueAt, sectionAt, exitAlong, resolvedDepth, runningMedian, doiIndexAt, gpu, title, colouring, position, colourOf, FLAG, MODEL_GLSL, TEXTURE_WIDTH, CARRY_STEPS, BELOW_TOP};
})();
