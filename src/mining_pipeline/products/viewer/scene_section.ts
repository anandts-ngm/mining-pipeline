// scene_section.js is generated from scene_section.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* A section through a 3-D model at any angle, drawn from the model's own cells
   (SceneModelCells): on the slice's own plane, a vertical or dipping section through the view or
   its horizontal cut, or on a surface a depth below the ground the view draws. Each pixel takes
   the value of the cell holding it, so the section shows the model's cells as they are, each at
   its own size and place, and nothing is drawn between their centres (the view's drawing
   standard, the owner's decisions of 9 December 2026). It is drawn unlit, on the model's own
   2nd-98th percentile stretch in its palette's full colour, as the packages draw a model, or,
   while the reader asks for it, on its quantity's shells' fixed scale in their colours
   (color_ramps.shell_scale_rgba), as the hung IP sections are (SceneModelCells.colouring).

   It is drawn over every cell holding a value in its run's footprint above its core depth,
   whatever its depth of investigation, its sensitivity or a bound of its inversion
   (FLAG.section), so where the model ends it ends at its cells' faces; from its run's core depth
   below the ground the view draws up to that ground and never above it (SceneModelCells.sectionAt).
   A cell beyond the model's judged depth of investigation (not FLAG.resolved) is drawn faint, at
   the view's faint share of full opacity, through the see-through pass, and the line of the
   depth of investigation, in the colour the hung sections draw theirs (the scene style's
   doi_line), is the step between the resolved cells and the rest, along their faces. */
const SceneSection = (() => {
    type Kit = ReturnType<typeof SceneThree.create>["layers"];
    type Cells = Awaited<ReturnType<typeof SceneModelCells.load>>;
    /** The ground the view draws: the height it draws the ground at (scene coordinates) and the
        eastings and northings of its terrain grid's nodes, evenly spaced, which a depth slice's
        triangles take so it follows the ground's every bend and a section is cut at; null
        without terrain. */
    type Ground = {at: (east: number, north: number) => number; columns: {x: ArrayLike<number>; y: ArrayLike<number>} | null};
    /** The ground's heights at its grid's nodes (scene-relative, in whole centimetres, which
        the graphics card reads as they are written), the grid's first node and steps
        (scene-relative) and its nodes along each axis. */
    type Heights = {z: Int32Array; x0: number; y0: number; dx: number; dy: number; nx: number; ny: number};
    /** What is drawn: the model (its key, or "" for none) on the slice's plane, or ``depth``
        metres below the ground where that is a number, on its own stretch or the shells' scale. */
    type State = {model: string; clip: Clip; depth: number | null; stretched: boolean};

    const say = SceneI18n.t, F = SceneModelCells.FLAG;
    const VERTEX = "varying vec3 at3;void main(){at3=position;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}";
    /* The ground the view draws at a point (scene-relative), the twin of the page's drawnZ: each
       square of the terrain grid's nodes split along its south-west to north-east diagonal, as
       the ground's triangles are; a point beyond the grid has none (1e30). */
    const GROUND_GLSL = `uniform highp isampler2D groundZ;uniform vec4 groundGrid;uniform ivec2 groundSize;uniform int groundOn;
float groundAt(vec2 p){if(groundOn==0)return 1e30;vec2 f=(p-groundGrid.xy)/groundGrid.zw;
 if(any(lessThan(f,vec2(0.)))||any(greaterThan(f,vec2(groundSize-1))))return 1e30;
 ivec2 c=min(ivec2(f),groundSize-2);vec2 t=f-vec2(c);
 float sw=float(texelFetch(groundZ,c,0).r)*.01,se=float(texelFetch(groundZ,c+ivec2(1,0),0).r)*.01,nw=float(texelFetch(groundZ,c+ivec2(0,1),0).r)*.01,ne=float(texelFetch(groundZ,c+ivec2(1,1),0).r)*.01;
 return t.x>=t.y?sw+t.x*(se-sw)+t.y*(ne-se):sw+t.y*(nw-sw)+t.x*(ne-nw);}`;
    // The GLSL twin of SceneModelCells.sectionAt, drawn in three parts (``part``): the resolved
    // cells and the line of the depth of investigation, solid (0); the cells beyond it, faint in
    // the see-through pass at ``alpha`` (1, ``seeOutput`` writing them); and the faint cells'
    // mark in the stencil, so the ground over the solids is laid over them as over the rest (2).
    // ``scale`` holds the colouring's limits (in log10 on a logarithmic one) and the last entry
    // of its band; ``logScale`` 1 on a logarithmic one. The line is drawn on the pixels where
    // the resolved cells meet the rest within what the section draws, both told from the
    // change across a pixel taken before any pixel is discarded: so it follows the cells'
    // faces and is never drawn along the section's own edge.
    const fragment = (seeOutput: string) => `${SceneModelCells.MODEL_GLSL}
${GROUND_GLSL}
uniform highp sampler2D band;uniform vec3 scale;uniform int logScale;uniform vec3 doiLine;uniform float coreDepth;uniform int part;uniform float alpha;uniform int transparencyPass;
varying vec3 at3;
void main(){float ground=groundAt(at3.xy);int cell=modelCell(at3),f=modelFlags(cell);
 bool kept=at3.z<=ground&&!(coreDepth>=0.&&ground<1e29&&at3.z<ground-coreDepth)&&(f&${F.value})!=0&&(f&${F.section})!=0;
 float drawn=kept?1.:0.,resolved=kept&&(f&${F.resolved})!=0?1.:0.;bool step=fwidth(resolved)>0.&&fwidth(drawn)==0.;
 if(!kept)discard;
 if(step){if(part!=0)discard;gl_FragColor=vec4(doiLine,1.);return;}
 if((part==0)!=(resolved>.5))discard;
 if(part==2){gl_FragColor=vec4(0.);return;}
 float v=modelValue(cell).x,x=logScale==1?(v>0.?log2(v)*.30102999566398120:-1e30):v;
 float t=clamp((x-scale.x)/(scale.y-scale.x),0.,1.);
 vec3 rgb=texelFetch(band,ivec2(int(floor(t*scale.z+.5)),0),0).rgb;
 if(part==0){gl_FragColor=vec4(rgb,1.);return;}
 float a=alpha;${seeOutput}}`;

    /** A box corner within this distance of the slice's plane lies on it. A display tolerance
        only: it lets a plane set through a corner, as a section along a box's diagonal or on its
        face is, take that corner once whatever the rounding of its place, and a plane touching
        the box at a corner or along an edge draw nothing; a micrometre is far below anything the
        view draws, and the section's own pixels still take the cell holding them. */
    const GRAZE_M = 1e-6;
    /** The polygon the plane through ``point`` with ``normal`` cuts from the box from ``lo`` to
        ``hi``: its corners in order around it, each once, fanned into triangles, with the given
        normal at each; null where the plane cuts the box in less than an area (it misses it or
        touches it only at a corner or along an edge). A plane on one of the box's faces cuts that
        face. The polygon's corners are the box's corners on the plane and the points where the
        box's edges cross it from one side to the other. */
    function planeShape(lo: Vec3, hi: Vec3, normal: Vec3, point: Vec3) {
        const size = Math.hypot(...normal);
        if (!(size > 0)) return null;
        const n = normal.map(x => x / size), corner = (k: number): Vec3 => [k & 1 ? hi[0] : lo[0], k & 2 ? hi[1] : lo[1], k & 4 ? hi[2] : lo[2]];
        const side = [0, 1, 2, 3, 4, 5, 6, 7].map(k => { const p = corner(k), s = (p[0] - point[0]) * n[0] + (p[1] - point[1]) * n[1] + (p[2] - point[2]) * n[2]; return Math.abs(s) <= GRAZE_M ? 0 : s; });
        const found: Vec3[] = [];
        for (let a = 0; a < 8; a++) {
            if (side[a] === 0) found.push(corner(a));
            for (const bit of [1, 2, 4]) {
                if (a & bit || side[a] * side[a | bit] >= 0) continue;
                const p = corner(a), q = corner(a | bit), t = side[a] / (side[a] - side[a | bit]);
                found.push([p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1]), p[2] + t * (q[2] - p[2])]);
            }
        }
        if (found.length < 3) return null;
        const middle = [0, 1, 2].map(a => found.reduce((s, p) => s + p[a], 0) / found.length);
        const u = Math.abs(n[2]) > 0.9 ? [1, 0, 0] : [-n[1], n[0], 0], length = Math.hypot(...u);
        const e = u.map(x => x / length), f = [n[1] * e[2] - n[2] * e[1], n[2] * e[0] - n[0] * e[2], n[0] * e[1] - n[1] * e[0]];
        const across = (p: Vec3, axis: number[]) => (p[0] - middle[0]) * axis[0] + (p[1] - middle[1]) * axis[1] + (p[2] - middle[2]) * axis[2];
        found.sort((p, q) => Math.atan2(across(p, f), across(p, e)) - Math.atan2(across(q, f), across(q, e)));
        const index: number[] = [];
        for (let k = 1; k + 1 < found.length; k++) index.push(0, k, k + 1);
        return {positions: found.flat(), normals: found.flatMap(() => normal), index};
    }

    function create(kit: Kit, models: SceneModel[], shells: SceneBody[], scales: Record<string, ShellScaleLegend>, origin: Vec3, ground: Ground, changed: () => void) {
        let state: State = {model: "", clip: {mode: 0}, depth: null, stretched: true}, shapeKey = "", status = "";
        type Mesh = InstanceType<typeof THREE.Mesh>;
        let drawn: {key: string; cells: Cells; meshes: Mesh[]; uniforms: Record<string, {value: unknown}>} | null = null;
        // The models whose cells have arrived, and those that could not be read.
        const ready = new Map<string, Cells>(), failed = new Set<string>(), textures = new Map<string, Record<string, {value: unknown}>>();
        const modelOf = (key: string) => models.find(model => model.key === key) ?? null;
        let heights: Heights | null | undefined, groundTexture: InstanceType<typeof THREE.DataTexture> | null = null;
        const FRAGMENT = fragment(kit.SEE_OUTPUT);
        // A section drawn takes the see-through pass, which draws its faint cells.
        kit.seen(() => drawn !== null);

        function texture(data: Int32Array | Float32Array | Uint8Array, channels: 1 | 3 | 4, width: number) {
            const rows = Math.max(1, Math.ceil(data.length / channels / width));
            if (rows > kit.maxTexture) throw new Error("This model has more cells than the device's textures hold");
            const isFloat = data instanceof Float32Array, isBytes = data instanceof Uint8Array;
            const padded = new (data.constructor as Int32ArrayConstructor | Float32ArrayConstructor | Uint8ArrayConstructor)(rows * width * (isBytes ? 4 : channels));
            if (isBytes) for (let i = 0; i < data.length / 3; i++) padded.set([data[3 * i], data[3 * i + 1], data[3 * i + 2], 255], 4 * i);
            else padded.set(data);
            const made = new THREE.DataTexture(padded, width, rows,
                isBytes ? THREE.RGBAFormat : channels === 4 ? (isFloat ? THREE.RGBAFormat : THREE.RGBAIntegerFormat) : THREE.RedIntegerFormat,
                isBytes ? THREE.UnsignedByteType : isFloat ? THREE.FloatType : THREE.IntType);
            made.minFilter = made.magFilter = THREE.NearestFilter; made.generateMipmaps = false; made.needsUpdate = true;
            return made;
        }
        /** The ground's heights at its terrain grid's nodes, read once; null without a terrain
            grid of evenly spaced nodes, where a section is cut at no ground. */
        function groundHeights() {
            if (heights !== undefined) return heights;
            const xs = ground.columns?.x, ys = ground.columns?.y;
            heights = null;
            if (!xs || !ys || xs.length < 2 || ys.length < 2) return heights;
            const nx = xs.length, ny = ys.length, dx = (xs[nx - 1] - xs[0]) / (nx - 1), dy = (ys[ny - 1] - ys[0]) / (ny - 1);
            if (!(dx > 0 && dy > 0) || nx > kit.maxTexture || ny > kit.maxTexture) return heights;
            const z = new Int32Array(nx * ny);
            for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) z[j * nx + i] = Math.round(100 * (ground.at(xs[i], ys[j]) - origin[2]));
            heights = {z, x0: xs[0] - origin[0], y0: ys[0] - origin[1], dx, dy, nx, ny};
            return heights;
        }
        /** The ground the view draws at a point (scene-relative), as the section's GLSL reads it
            (GROUND_GLSL), or null beyond the terrain grid. */
        function groundOf(point: ArrayLike<number>) {
            const h = groundHeights();
            if (!h) return null;
            const fx = (point[0] - h.x0) / h.dx, fy = (point[1] - h.y0) / h.dy;
            if (fx < 0 || fy < 0 || fx > h.nx - 1 || fy > h.ny - 1) return null;
            const i = Math.min(Math.floor(fx), h.nx - 2), j = Math.min(Math.floor(fy), h.ny - 2), tx = fx - i, ty = fy - j;
            const sw = h.z[j * h.nx + i] / 100, se = h.z[j * h.nx + i + 1] / 100, nw = h.z[(j + 1) * h.nx + i] / 100, ne = h.z[(j + 1) * h.nx + i + 1] / 100;
            return tx >= ty ? sw + tx * (se - sw) + ty * (ne - se) : sw + ty * (nw - sw) + tx * (ne - nw);
        }
        /** The ground's uniforms, its heights a texture of one float a node. */
        function groundUniforms() {
            const h = groundHeights();
            // Without terrain the shader reads no ground, but its integer sampler is still bound
            // to an integer texture: one of another kind fails the draw.
            groundTexture ??= h ? texture(h.z, 1, h.nx) : texture(new Int32Array(4), 1, 2);
            return {groundZ: {value: groundTexture}, groundGrid: {value: h ? [h.x0, h.y0, h.dx, h.dy] : [0, 0, 1, 1]},
                groundSize: {value: h ? [h.nx, h.ny] : [2, 2]}, groundOn: {value: h ? 1 : 0}};
        }
        /** Sets the colours a section reads (its colouring's band and limits) for ``stretched``,
            in the uniforms its materials share. */
        function colour(uniforms: Record<string, {value: unknown}>, model: SceneModel, stretched: boolean) {
            const c = SceneModelCells.colouring(model, scales, stretched);
            if (!c) throw new Error("The page holds no colour band for this model's scale");
            const set = (name: string, value: unknown) => { const held = uniforms[name]; if (held) held.value = value; else uniforms[name] = {value}; };
            if (uniforms["colouring"]?.value === c.key) return;
            (uniforms["band"]?.value as {dispose?: () => void} | undefined)?.dispose?.();
            set("band", texture(c.band, 3, c.band.length / 3));
            set("scale", [c.low, c.high, c.band.length / 3 - 1]);
            set("logScale", c.log ? 1 : 0);
            set("colouring", c.key);
        }
        /** The uniforms a model's section reads its cells and colours from, on the graphics card
            while the model is drawn (a licence-wide model's take some tens of megabytes). */
        function uniformsOf(cells: Cells) {
            let made = textures.get(cells.model.key);
            if (made) return made;
            textures.forEach(held => { for (const [name, uniform] of Object.entries(held)) if (name !== "groundZ") (uniform.value as {dispose?: () => void})?.dispose?.(); });
            textures.clear();
            const data = SceneModelCells.gpu(cells);
            made = {
                cellF: {value: texture(data.cellF, 4, data.width)}, cellI: {value: texture(data.cellI, 4, data.width)}, cellNodes: {value: texture(data.nodes, 1, data.width)},
                tree: {value: [...cells.origin, cells.finest]}, treeRoots: {value: cells.roots}, treeDepth: {value: cells.depth},
                doiLine: {value: kit.style.doi_line}, coreDepth: {value: cells.model.core_depth_m ?? -1}, ...groundUniforms(),
            };
            colour(made, cells.model, state.stretched);
            textures.set(cells.model.key, made);
            return made;
        }
        /** The octree's box, scene-relative: its lowest and highest corners. */
        function box(cells: Cells): [Vec3, Vec3] {
            const span = 2 ** cells.depth * cells.finest, o = cells.origin;
            return [o, [o[0] + cells.roots[0] * span, o[1] + cells.roots[1] * span, o[2] + cells.roots[2] * span]];
        }
        /** The surface ``depth`` metres below the ground over the model's box, on the terrain
            grid's nodes and the box's edges, each square of nodes split as the ground's are. */
        function depthShape(cells: Cells, depth: number) {
            const [lo, hi] = box(cells), O = origin;
            // The nodes along one axis: the box's edges and the terrain grid's nodes between them.
            const along = (axis: 0 | 1, values: ArrayLike<number> | undefined) =>
                [lo[axis], ...(values ? Array.from(values, v => v - O[axis]).filter(v => v > lo[axis] && v < hi[axis]) : []), hi[axis]];
            const xs = along(0, ground.columns?.x), ys = along(1, ground.columns?.y);
            const positions: number[] = [], normals: number[] = [], index: number[] = [];
            for (const y of ys) for (const x of xs) { positions.push(x, y, ground.at(x + O[0], y + O[1]) - O[2] - depth); normals.push(0, 0, 1); }
            const nx = xs.length;
            for (let j = 0; j + 1 < ys.length; j++) for (let i = 0; i + 1 < nx; i++) {
                const sw = j * nx + i, se = sw + 1, nw = sw + nx, ne = nw + 1;
                index.push(sw, se, ne, sw, ne, nw);
            }
            return {positions, normals, index};
        }
        function shapeOf(cells: Cells) {
            const c = state.clip;
            if (state.depth !== null) return depthShape(cells, state.depth);
            if (c.mode === 1) return planeShape(...box(cells), [c.n[0], c.n[1], c.nz ?? 0], [c.c[0], c.c[1], c.cz ?? 0]);
            if (c.mode === 2) return planeShape(...box(cells), [0, 0, 1], [0, 0, c.z]);
            return null;
        }
        function release() {
            if (!drawn) return;
            for (const mesh of drawn.meshes) { kit.remove(mesh); (mesh.material as InstanceType<typeof THREE.ShaderMaterial>).dispose(); }
            drawn.meshes[0].geometry.dispose();
            drawn = null; shapeKey = "";
        }
        function install(cells: Cells) {
            const key = JSON.stringify([cells.model.key, state.clip, state.depth]);
            if (drawn && shapeKey === key) return;
            release();
            const made = shapeOf(cells);
            if (!made) return;
            const uniforms = uniformsOf(cells);
            const geometry = new THREE.BufferGeometry();
            geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(made.positions), 3));
            geometry.setAttribute("normal", new THREE.BufferAttribute(new Float32Array(made.normals), 3));
            geometry.setIndex(new THREE.BufferAttribute(new Uint32Array(made.index), 1));
            geometry.computeBoundingSphere();
            const own = (part: number, settings: Partial<InstanceType<typeof THREE.ShaderMaterial>> = {}, extra: Record<string, {value: unknown}> = {}) =>
                kit.material(VERTEX, FRAGMENT, {...uniforms, part: {value: part}, alpha: {value: 1}, transparencyPass: {value: 0}, ...extra}, {clipping: false, ...settings});
            // The resolved cells are drawn as a solid is, marking the stencil so the ground over
            // them is laid at the ground's opacity over the solids, and again for their depth
            // alone in the see-through pass; the faint cells are laid in that pass and mark the
            // stencil too.
            const solid = kit.stencil(own(0), kit.MARKED, kit.MARKED);
            const depth = kit.stencil(own(0, {colorWrite: false}), kit.MARKED, kit.MARKED);
            const faint = kit.seeThrough(kit.stencil(own(1, {}, {alpha: {value: kit.faint.beyond}, transparencyPass: kit.seePass}), kit.MARKED, kit.MARKED));
            const mark = kit.stencil(own(2, {colorWrite: false, depthWrite: false}), kit.MARKED, kit.MARKED);
            const meshes = [kit.add(new THREE.Mesh(geometry, solid), "section", kit.ORDER.solid, kit.LAYER.first),
                kit.add(new THREE.Mesh(geometry, depth), "", kit.ORDER.solid, kit.LAYER.ranked),
                kit.add(new THREE.Mesh(geometry, faint), "section", kit.ORDER.solid, kit.LAYER.see),
                kit.add(new THREE.Mesh(geometry, mark), "", kit.ORDER.mark, kit.LAYER.first)];
            drawn = {key: cells.model.key, cells, meshes, uniforms};
            shapeKey = key;
        }
        /** Draws what ``next`` asks for before the frame is drawn; a model whose cells have not
            arrived is read, and drawn once they have (``changed``). */
        function sync(next: State) {
            state = next;
            const model = modelOf(state.model);
            if (!model || state.depth === null && state.clip.mode === 0) { release(); status = model ? say("Choose a section or a depth to draw the model on.") : ""; return; }
            if (failed.has(model.key)) { release(); status = say("The model's cells could not be read."); return; }
            const cells = ready.get(model.key);
            if (!cells) {
                release(); status = say("Reading the model's cells…");
                SceneModelCells.load(model, origin).then(arrived => { ready.set(model.key, arrived); }, () => { failed.add(model.key); }).then(changed);
                return;
            }
            try { install(cells); if (drawn) colour(drawn.uniforms, model, state.stretched); } catch (error) { failed.add(model.key); release(); status = say(String((error as Error).message || error)); return; }
            status = drawn ? "" : say("The section does not cross this model.");
        }
        /** Whether a point on the section drawn (scene-relative) lies beyond its model's depth of
            investigation, its own cell not resolved; null where the section draws nothing there. */
        function belowDoi(point: Vec3) {
            const at = drawnAt(point);
            return drawn && at ? !(drawn.cells.flags[at.cell] & F.resolved) : null;
        }
        /** What the section draws at a point on it (scene-relative), as its GLSL draws it
            (SceneModelCells.sectionAt), or null where it draws nothing. */
        function drawnAt(point: Vec3) {
            return drawn ? SceneModelCells.sectionAt(drawn.cells, point, groundOf(point)) : null;
        }
        /** The model's value the section draws at a point on it (scene-relative), or null where
            it draws none. */
        function valueAt(point: Vec3) {
            return drawnAt(point)?.value ?? null;
        }
        /** What the section shows at a point on it (scene-relative): the model's value there, as
            drawn, and whether it lies below the model's depth of investigation. */
        function reading(point: Vec3) {
            const at = drawnAt(point);
            if (!drawn || !at) return "";
            const model = drawn.cells.model;
            const text = `${SceneModelCells.title(model, shells)}: ${Number(at.value.toPrecision(3)).toLocaleString("en-US", {maximumFractionDigits: 8})} ${model.unit}`;
            return belowDoi(point) ? `${text} · ${say("below the depth of investigation")}` : text;
        }
        return {sync, reading, valueAt, groundOf, belowDoi, covers: (point: Vec3) => valueAt(point) !== null, status: () => status, drawn: () => drawn?.key ?? ""};
    }

    /** The models a section or a volume can be drawn of, as options of a list, the chosen one
        selected, with ``none`` first. */
    function options(models: SceneModel[], shells: SceneBody[], chosen: string, none: string) {
        const escape = SceneI18n.escapeHTML, titles = models.map(model => SceneModelCells.title(model, shells));
        // Two models can share a title, as two chargeability fits of one joint model do: each is
        // told apart by its scope's own name (IP_3D, IP_3D_2), or by its whole scope where two
        // runs gave their models one name.
        const own = (model: SceneModel) => model.scope.split(": ").pop()!;
        const named = titles.map((title, k) => {
            const twins = models.filter((_, j) => titles[j] === title), model = models[k]!;
            if (twins.length < 2) return title;
            return `${title} (${twins.filter(twin => own(twin) === own(model)).length > 1 ? model.scope : own(model)})`;
        });
        return `<option value=""${chosen ? "" : " selected"}>${escape(say(none))}</option>` + models.map((model, k) =>
            `<option value="${escape(model.key)}"${model.key === chosen ? " selected" : ""}>${escape(named[k]!)}</option>`).join("");
    }

    return {create, options, planeShape, GRAZE_M};
})();
