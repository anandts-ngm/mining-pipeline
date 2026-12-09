// scene_section.js is generated from scene_section.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* A section through a 3-D model at any angle, drawn from the model's own cells
   (SceneModelCells): on the slice's own plane, a vertical or dipping section through the view or
   its horizontal cut, or on a surface a depth below the ground the view draws. The section is
   the one exception the display policy makes to drawing values cell for cell: it is drawn
   linearly between the centres of the model's cells, by the rule the packages draw their model
   sections by, so at each centre it is that cell's value and between them it never leaves the
   values of the cells around. It is drawn unlit, on the model's own 2nd-98th percentile stretch
   in its palette's full colour, as the packages draw a model, or, while the reader asks for it,
   on its quantity's shells' fixed scale in their colours (color_ramps.shell_scale_rgba), as the
   hung IP sections are (SceneModelCells.colouring).

   It is drawn as the packages draw a model's sections and depth slices
   (ip_section_display.volume_section, the IP package's depth slices, drill_package_sections),
   not cut as the solids are: over every cell holding a value in its run's footprint above its
   core depth, whatever its depth of investigation, its sensitivity or a bound of its inversion
   (FLAG.section), each pixel whole by the cell holding it, so where the model ends it ends at
   its cells' faces; from its run's core depth below the ground the view draws up to that
   ground and never above it, both smooth as the packages' are, each column's uppermost cell
   carried up to the ground (SceneModelCells.sectionAt); and with its line of
   the depth of investigation, in the colour the hung sections draw theirs (the scene style's
   doi_line), between the cells on either side of it, beyond which it goes on, as the packages'
   sections do. Cut where each cell's own judgement left it out, as the solids are, its outline
   was a field of notches and holes, each cell's corner on a dipping plane a triangle. */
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
    type Heights = {z: Int32Array; x0: number; y0: number; dx: number; dy: number; nx: number; ny: number; top: number};
    /** What is drawn: the model (its key, or "" for none) on the slice's plane, or ``depth``
        metres below the ground where that is a number, on its own stretch or the shells' scale. */
    type State = {model: string; clip: Clip; depth: number | null; stretched: boolean};

    const say = SceneI18n.t, F = SceneModelCells.FLAG;
    /** The line of a section's depth of investigation (doiLineOf): none, a section's running
        median, or a slice's contour. */
    type DoiLine = {mode: 0} | {mode: 1; o: Vec3; e: Vec3; d: Vec3; u0: number; du: number; v: Float32Array}
        | {mode: 2; plane: number[]; depth: number; zOf: (x: number, y: number) => number | null};
    // The packages' section grid's step (ip_section_display.DISPLAY_STEP_M), which the line is
    // sampled at along a section, and how far either side of a station their running median
    // reaches (DOI_MEDIAN_HALF_WIDTH_M) for a page whose models do not carry it.
    const DISPLAY_STEP_M = 2.5, DOI_MEDIAN_HALF_WIDTH_M = 100;
    /** A value at ``x`` between the points ``known`` ([x, value], in order of x), held at its
        ends: numpy's interp, by which the packages lay a line's DOI between its stations. */
    function interpolated(x: number, known: number[][]) {
        if (!known.length) return NaN;
        if (x <= known[0][0]) return known[0][1];
        for (let k = 1; k < known.length; k++) {
            const [xa, ya] = known[k - 1], [xb, yb] = known[k];
            if (x <= xb) return ya + (yb - ya) * (x - xa) / (xb - xa);
        }
        return known[known.length - 1][1];
    }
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
    /* The depth of investigation as the packages draw it (DoiLine). On a section (``doiMode`` 1)
       doiOffset is how far below the line a point lies along the plane's down-dip axis
       ``doiD``, the line's offsets ``doiV`` sampled along its strike axis ``doiE`` from
       ``doiS``.x every ``doiS``.y for ``doiS``.z samples, linear between them. On a slice
       (``doiMode`` 2) doiContour is the model's DOI index less its level, linear between the
       nodes of the finest cells' lattice (SceneModelCells.doiIndexAt), each at the slice's
       height there: ``sliceDepth`` below the ground, else on the plane ``doiPlane`` (its
       normal and its offset). Each is 1e30 where there is no line. */
    const DOI_GLSL = `uniform highp isampler2D cellDoi;uniform int doiMode;uniform float doiLevel;uniform vec3 doiO;uniform vec3 doiE;uniform vec3 doiD;
uniform vec3 doiS;uniform highp sampler2D doiV;uniform vec4 doiPlane;uniform float sliceDepth;
float doiOffset(vec3 p){float u=dot(p-doiO,doiE),v=dot(p-doiO,doiD),j=(u-doiS.x)/doiS.y;if(j<0.||j>doiS.z-1.)return 1e30;
 int k=min(int(j),int(doiS.z)-2);float a=texelFetch(doiV,ivec2(k,0),0).r,b=texelFetch(doiV,ivec2(k+1,0),0).r;if(a>1e29||b>1e29)return 1e30;return v-mix(a,b,j-float(k));}
float sliceZ(vec2 q){if(sliceDepth>=0.){float g=groundAt(q);return g>1e29?1e30:g-sliceDepth;}return (doiPlane.w-doiPlane.x*q.x-doiPlane.y*q.y)/doiPlane.z;}
float doiContour(vec3 p){vec2 f=(p.xy-tree.xy)/tree.w-.5,i=floor(f),t=f-i;float s[4];
 for(int k=0;k<4;k++){vec2 q=tree.xy+(i+vec2(float(k&1),float(k>>1))+.5)*tree.w;float z=sliceZ(q);if(z>1e29)return 1e30;int c=modelCell(vec3(q,z));
  if(c<0||(texelFetch(cellI,texel(c),0).g&${F.section})==0)return 1e30;float d=intBitsToFloat(texelFetch(cellDoi,texel(c),0).r);if(isnan(d))return 1e30;s[k]=d;}
 return mix(mix(s[0],s[1],t.x),mix(s[2],s[3],t.x),t.y)-doiLevel;}`;
    // The GLSL twin of SceneModelCells.sectionAt. ``scale`` holds the colouring's limits (in
    // log10 on a logarithmic one) and the last entry of its band; ``logScale`` 1 on a
    // logarithmic one; ``logged`` 1 where the model is weighed in log10. The line of the depth
    // of investigation is drawn about a pixel either side of where its offset is nought, its
    // offset's change across a pixel taken before any pixel is discarded.
    const FRAGMENT = `${SceneModelCells.MODEL_GLSL}
${GROUND_GLSL}
${DOI_GLSL}
uniform highp sampler2D band;uniform vec3 scale;uniform int logScale;uniform int logged;uniform vec3 doiLine;uniform float coreDepth;
varying vec3 at3;
int flagsOf(int c){return c<0?0:texelFetch(cellI,texel(c),0).g&255;}
void main(){float doiG=doiMode==1?doiOffset(at3):doiMode==2?doiContour(at3):1e30,doiW=fwidth(doiG);
 float ground=groundAt(at3.xy);if(at3.z>ground||coreDepth>=0.&&ground<1e29&&at3.z<ground-coreDepth)discard;
 int cell=modelCell(at3);int f=flagsOf(cell);vec3 at=at3;
 if((f&${F.value})==0){cell=-1;
  if(ground<1e29)for(int k=1;k<=${SceneModelCells.CARRY_STEPS};k++){int c=modelCell(at3-vec3(0.,0.,float(k)*tree.w*.5));int g=flagsOf(c);if((g&${F.value})==0)continue;
   if((g&${F.section})!=0){float side=tree.w*float(1<<(texelFetch(cellI,texel(c),0).r&15));cell=c;f=g;at=vec3(at3.xy,texelFetch(cellF,texel(c),0).z+side*(.5-${SceneModelCells.BELOW_TOP}));}break;}
  if(cell<0)discard;}
 else if((f&${F.section})==0)discard;
 if(abs(doiG)<1e29&&doiW<1e20&&abs(doiG)<doiW){gl_FragColor=vec4(doiLine,1.);return;}
 vec2 v=modelValue(cell,at);if(v.y<.5)discard;
 float x=logScale==1?(logged==1?v.x:v.x>0.?log2(v.x)*.30102999566398120:-1e30):(logged==1?pow(10.,v.x):v.x);
 float t=clamp((x-scale.x)/(scale.y-scale.x),0.,1.);
 gl_FragColor=vec4(texelFetch(band,ivec2(int(floor(t*scale.z+.5)),0),0).rgb,1.);}`;

    function create(kit: Kit, models: SceneModel[], shells: SceneBody[], scales: Record<string, ShellScaleLegend>, origin: Vec3, ground: Ground, changed: () => void) {
        let state: State = {model: "", clip: {mode: 0}, depth: null, stretched: true}, shapeKey = "", status = "";
        let drawn: {key: string; cells: Cells; mesh: InstanceType<typeof THREE.Mesh>; ranked: InstanceType<typeof THREE.Mesh>; uniforms: Record<string, {value: unknown}>} | null = null;
        // The models whose cells have arrived, and those that could not be read.
        const ready = new Map<string, Cells>(), failed = new Set<string>(), textures = new Map<string, Record<string, {value: unknown}>>();
        const modelOf = (key: string) => models.find(model => model.key === key) ?? null;
        let heights: Heights | null | undefined, groundTexture: InstanceType<typeof THREE.DataTexture> | null = null;
        // The depth of investigation of the section drawn (doiLineOf).
        let doi: DoiLine = {mode: 0};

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
            heights = {z, x0: xs[0] - origin[0], y0: ys[0] - origin[1], dx, dy, nx, ny, top: z.reduce((high, at) => Math.max(high, at), -Infinity) / 100};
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
                cellF: {value: texture(data.cellF, 4, data.width)}, cellI: {value: texture(data.cellI, 4, data.width)},
                cellNodes: {value: texture(data.nodes, 1, data.width)}, cellLists: {value: texture(data.lists, 1, data.width)},
                tree: {value: [...cells.origin, cells.finest]}, treeRoots: {value: cells.roots}, treeDepth: {value: cells.depth},
                logged: {value: cells.model.log ? 1 : 0}, doiLine: {value: kit.style.doi_line}, coreDepth: {value: cells.model.core_depth_m ?? -1}, ...groundUniforms(),
                cellDoi: {value: texture(data.doi, 1, data.width)}, doiLevel: {value: cells.doiLevel}, doiMode: {value: 0},
                doiO: {value: [0, 0, 0]}, doiE: {value: [1, 0, 0]}, doiD: {value: [0, 0, -1]}, doiS: {value: [0, 1, 2]}, doiV: {value: texture(new Float32Array(8), 4, 2)},
                doiPlane: {value: [0, 0, 1, 0]}, sliceDepth: {value: -1},
            };
            colour(made, cells.model, state.stretched);
            textures.set(cells.model.key, made);
            return made;
        }
        /** The octree's box, scene-relative: its lowest and highest corners, its top raised
            towards the highest ground the view draws, as far as a section carries a column's
            uppermost cell up to the ground (SceneModelCells.CARRY_STEPS), for a model whose
            mesh stops below the view's ground. */
        function box(cells: Cells): [Vec3, Vec3] {
            const span = 2 ** cells.depth * cells.finest, o = cells.origin, top = o[2] + cells.roots[2] * span;
            const ground = groundHeights()?.top ?? -Infinity, reach = SceneModelCells.CARRY_STEPS * cells.finest / 2;
            return [o, [o[0] + cells.roots[0] * span, o[1] + cells.roots[1] * span, Math.max(top, Math.min(ground, top + reach))]];
        }
        /** The slice's plane across the model's box: its corners in order around it, fanned into
            triangles, with the plane's normal at each. */
        function planeShape(cells: Cells, normal: Vec3, point: Vec3) {
            const [lo, hi] = box(cells), corner = (k: number): Vec3 => [k & 1 ? hi[0] : lo[0], k & 2 ? hi[1] : lo[1], k & 4 ? hi[2] : lo[2]];
            const side = (p: Vec3) => (p[0] - point[0]) * normal[0] + (p[1] - point[1]) * normal[1] + (p[2] - point[2]) * normal[2], found: Vec3[] = [];
            for (let a = 0; a < 8; a++) for (const bit of [1, 2, 4]) {
                if (a & bit) continue;
                const p = corner(a), q = corner(a | bit), sp = side(p), sq = side(q);
                if (sp === 0) found.push(p);
                else if (sp * sq < 0) { const t = sp / (sp - sq); found.push([p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1]), p[2] + t * (q[2] - p[2])]); }
            }
            if (found.length < 3) return null;
            const middle = [0, 1, 2].map(a => found.reduce((s, p) => s + p[a], 0) / found.length);
            const u = Math.abs(normal[2]) > 0.9 ? [1, 0, 0] : [-normal[1], normal[0], 0], length = Math.hypot(...u);
            const e = u.map(x => x / length), f = [normal[1] * e[2] - normal[2] * e[1], normal[2] * e[0] - normal[0] * e[2], normal[0] * e[1] - normal[1] * e[0]];
            const angle = (p: Vec3) => Math.atan2((p[0] - middle[0]) * f[0] + (p[1] - middle[1]) * f[1] + (p[2] - middle[2]) * f[2], (p[0] - middle[0]) * e[0] + (p[1] - middle[1]) * e[1] + (p[2] - middle[2]) * e[2]);
            found.sort((p, q) => angle(p) - angle(q));
            const index: number[] = [];
            for (let k = 1; k + 1 < found.length; k++) index.push(0, k, k + 1);
            return {positions: found.flat(), normals: found.flatMap(() => normal), index};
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
            if (c.mode === 1) return planeShape(cells, [c.n[0], c.n[1], c.nz ?? 0], [c.c[0], c.c[1], c.cz ?? 0]);
            if (c.mode === 2) return planeShape(cells, [0, 0, 1], [0, 0, c.z]);
            return null;
        }
        function release() {
            if (!drawn) return;
            for (const mesh of [drawn.mesh, drawn.ranked]) { kit.remove(mesh); (mesh.material as InstanceType<typeof THREE.ShaderMaterial>).dispose(); }
            drawn.mesh.geometry.dispose();
            drawn = null; shapeKey = "";
        }
        function install(cells: Cells) {
            const key = JSON.stringify([cells.model.key, state.clip, state.depth]);
            if (drawn && shapeKey === key) return;
            release();
            const made = shapeOf(cells);
            if (!made) return;
            const uniforms = uniformsOf(cells), shader = FRAGMENT, line = doiLineOf(cells, made.positions);
            uniforms["doiMode"]!.value = line.mode;
            if (line.mode === 1) {
                (uniforms["doiV"]!.value as {dispose: () => void}).dispose();
                Object.assign(uniforms["doiO"]!, {value: line.o}); uniforms["doiE"]!.value = line.e; uniforms["doiD"]!.value = line.d;
                uniforms["doiS"]!.value = [line.u0, line.du, line.v.length / 4]; uniforms["doiV"]!.value = texture(line.v, 4, line.v.length / 4);
            } else if (line.mode === 2) {
                uniforms["doiPlane"]!.value = line.plane; uniforms["sliceDepth"]!.value = line.depth;
            }
            doi = line;
            const geometry = new THREE.BufferGeometry();
            geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(made.positions), 3));
            geometry.setAttribute("normal", new THREE.BufferAttribute(new Float32Array(made.normals), 3));
            geometry.setIndex(new THREE.BufferAttribute(new Uint32Array(made.index), 1));
            geometry.computeBoundingSphere();
            // Drawn as a solid is, marking the stencil so the ground over it is laid at the ground's
            // opacity over the solids, and again for its depth alone in the see-through pass.
            const solid = kit.stencil(kit.material(VERTEX, shader, uniforms, {clipping: false}), kit.MARKED, kit.MARKED);
            const depth = kit.stencil(kit.material(VERTEX, shader, uniforms, {clipping: false, colorWrite: false}), kit.MARKED, kit.MARKED);
            const mesh = kit.add(new THREE.Mesh(geometry, solid), "section", kit.ORDER.solid, kit.LAYER.first);
            const ranked = kit.add(new THREE.Mesh(geometry, depth), "", kit.ORDER.solid, kit.LAYER.ranked);
            drawn = {key: cells.model.key, cells, mesh, ranked, uniforms};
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
        /** The depth of investigation of the section drawn as the packages draw it, worked out
            for each plane the section is drawn on. On a section (a plane dipping 45 degrees or
            more) the running median of the base of the resolved cells along its columns, as an
            IP line's section draws it (ip_section_display.resolved_base): each column the
            plane's down-dip line from the ground, a station every finest cell's side along its
            strike, the median over the stations within ``doi_median_m`` either side, and
            between stations the depth interpolated below the ground (``v``, its offset along the down-dip axis
            ``d`` from ``o`` at each of its samples, every ``du`` from ``u0`` along the strike
            axis ``e``; 1e30 where there is none). On a slice (a depth below the ground, an
            elevation, a plane flatter than 45 degrees) the contour of its DOI index at its
            level, as the IP 3-D package's depth slices draw it (ip_package._draw_doi_edge;
            SceneModelCells.doiIndexAt), its height ``depth`` below the ground (else -1) or on
            ``plane`` (its unit normal and offset). */
        function doiLineOf(cells: Cells, positions: number[]): DoiLine {
            const c = state.clip, F = SceneModelCells;
            if (state.depth !== null) {
                const depth = state.depth;
                return {mode: 2, plane: [0, 0, 1, 0], depth, zOf: (x, y) => { const g = groundOf([x, y, 0]); return g === null ? null : g - depth; }};
            }
            if (c.mode === 2) return {mode: 2, plane: [0, 0, 1, c.z], depth: -1, zOf: () => c.z};
            if (c.mode !== 1) return {mode: 0};
            const raw = [c.n[0], c.n[1], c.nz ?? 0], size = Math.hypot(...raw), n = raw.map(x => x / size) as Vec3, o: Vec3 = [c.c[0], c.c[1], c.cz ?? 0];
            const offset = n[0] * o[0] + n[1] * o[1] + n[2] * o[2];
            if (Math.abs(n[2]) > Math.SQRT1_2) return {mode: 2, plane: [...n, offset], depth: -1, zOf: (x, y) => (offset - n[0] * x - n[1] * y) / n[2]};
            const flat = Math.hypot(n[0], n[1]), e: Vec3 = [-n[1] / flat, n[0] / flat, 0];
            let d: Vec3 = [n[1] * e[2] - n[2] * e[1], n[2] * e[0] - n[0] * e[2], n[0] * e[1] - n[1] * e[0]];
            if (d[2] > 0) d = [-d[0], -d[1], -d[2]];
            const along = (p: ArrayLike<number>, axis: Vec3) => (p[0] - o[0]) * axis[0] + (p[1] - o[1]) * axis[1] + (p[2] - o[2]) * axis[2];
            const us: number[] = [], vs: number[] = [];
            for (let k = 0; k < positions.length; k += 3) { const p = positions.slice(k, k + 3); us.push(along(p, e)); vs.push(along(p, d)); }
            const [u0, u1, v0, v1] = [Math.min(...us), Math.max(...us), Math.min(...vs), Math.max(...vs)];
            const point = (u: number, v: number): Vec3 => [o[0] + u * e[0] + v * d[0], o[1] + u * e[1] + v * d[1], o[2] + u * e[2] + v * d[2]];
            // Where the column at ``u`` meets the ground the view draws, along its down-dip line.
            const groundV = (u: number) => {
                const below = (v: number) => { const p = point(u, v), g = groundOf(p); return g === null ? null : p[2] <= g; };
                let high = v0;
                if (below(high)) return high;
                for (let v = v0 + cells.finest / 2; v <= v1; v += cells.finest / 2) {
                    const under = below(v);
                    if (under === null) return null;
                    if (!under) { high = v; continue; }
                    let low = v;
                    for (let k = 0; k < 30; k++) { const middle = (high + low) / 2; if (below(middle)) low = middle; else high = middle; }
                    return low;
                }
                return null;
            };
            const stations: number[] = [];
            for (let u = u0 + cells.finest / 2; u <= u1; u += cells.finest) stations.push(u);
            const depths = stations.map(u => { const v = groundV(u); return v === null ? NaN : F.resolvedDepth(cells, point(u, v), d, v1 - v); });
            const smoothed = F.runningMedian(depths, stations, cells.model.doi_median_m ?? DOI_MEDIAN_HALF_WIDTH_M);
            const known = stations.map((u, k) => [u, smoothed[k]]).filter(([, depth]) => Number.isFinite(depth));
            const count = Math.max(2, Math.min(4096, Math.ceil((u1 - u0) / DISPLAY_STEP_M) + 1)), du = (u1 - u0) / (count - 1), v = new Float32Array(4 * count);
            for (let j = 0; j < count; j++) {
                const u = u0 + j * du, top = groundV(u), depth = interpolated(u, known);
                v[4 * j] = top === null || !Number.isFinite(depth) ? 1e30 : top + depth;
            }
            return {mode: 1, o, e, d, u0, du, v};
        }
        /** Whether a point on the section drawn (scene-relative) lies below its depth of
            investigation as its line is drawn; null where it has no line there. */
        function belowDoi(point: Vec3) {
            if (!drawn || doi.mode === 0) return null;
            if (doi.mode === 2) {
                const index = SceneModelCells.doiIndexAt(drawn.cells, point[0], point[1], doi.zOf);
                return index === null ? null : index > drawn.cells.doiLevel;
            }
            const u = (point[0] - doi.o[0]) * doi.e[0] + (point[1] - doi.o[1]) * doi.e[1] + (point[2] - doi.o[2]) * doi.e[2];
            const v = (point[0] - doi.o[0]) * doi.d[0] + (point[1] - doi.o[1]) * doi.d[1] + (point[2] - doi.o[2]) * doi.d[2];
            const j = (u - doi.u0) / doi.du, n = doi.v.length / 4;
            if (j < 0 || j > n - 1) return null;
            const k = Math.min(Math.floor(j), n - 2), a = doi.v[4 * k], b = doi.v[4 * k + 4];
            return a > 1e29 || b > 1e29 ? null : v > a + (b - a) * (j - k);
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
        return {sync, reading, valueAt, groundOf, belowDoi, doiLine: () => doi, covers: (point: Vec3) => valueAt(point) !== null, status: () => status, drawn: () => drawn?.key ?? ""};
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

    return {create, options};
})();
