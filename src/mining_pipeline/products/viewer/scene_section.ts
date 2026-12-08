// scene_section.js is generated from scene_section.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* A section through a 3-D model at any angle, drawn from the model's own cells
   (SceneModelCells): on the slice's own plane, a vertical or dipping section through the view or
   its horizontal cut, or on a surface a depth below the ground the view draws. The section is
   the one exception the display policy makes to drawing values cell for cell: it is drawn
   linearly between the centres of the model's cells, by the rule the packages draw their model
   sections by, so at each centre it is that cell's value and between them it never leaves the
   values of the cells around. It is drawn unlit, in the colours of its quantity's shells on their
   fixed scale (color_ramps.shell_scale_rgba), as the hung IP sections are.

   It is drawn where the view's shells would be, in the cells the model's solids hold (inside the
   depth of investigation, under the ground, above the core depth, in the footprint, above the
   sensitivity floor and not held at a bound of the inversion): a magnetic model's cells beyond
   its depth of investigation are drawn dotted while the reader shows them, as its shells' parts
   beyond are, and nothing else is drawn. Its line of the depth of investigation, in the colour
   the hung sections draw theirs (the scene style's doi_line), runs between the cells on either
   side of it, wherever the model's cells are held. */
const SceneSection = (() => {
    type Kit = ReturnType<typeof SceneThree.create>["layers"];
    type Cells = Awaited<ReturnType<typeof SceneModelCells.load>>;
    /** The ground a depth slice follows: the height the view draws the ground at (scene
        coordinates) and the eastings and northings of its terrain grid's nodes, which the slice's
        triangles take so it follows the ground's every bend; null without terrain. */
    type Ground = {at: (east: number, north: number) => number; columns: {x: ArrayLike<number>; y: ArrayLike<number>} | null};
    /** What is drawn: the model (its key, or "" for none) on the slice's plane, or ``depth``
        metres below the ground where that is a number, and whether a magnetic model's cells
        beyond its depth of investigation are shown. */
    type State = {model: string; clip: Clip; depth: number | null; beyond: boolean};

    const say = SceneI18n.t;
    const VERTEX = "varying vec3 at3;varying vec3 vn;varying float vd;void main(){at3=position;vec4 seen=modelViewMatrix*vec4(position,1.);vd=length(seen.xyz);vn=normalize(normalMatrix*normal);gl_Position=projectionMatrix*seen;}";
    // ``scale`` the scale's limits in log10 and the last entry of its band; ``logged`` 1 where the
    // model is weighed in log10. A pixel whose own cell is held and a pixel beside it on the
    // screen in a held cell on the other side of the depth of investigation draw the line.
    const fragment = (stipple: string) => `${SceneModelCells.MODEL_GLSL}
uniform highp sampler2D band;uniform vec3 scale;uniform int logged;uniform int beyondOn;uniform vec3 doiLine;uniform vec3 up;
varying vec3 at3;varying vec3 vn;varying float vd;
#define wp at3
${stipple}
int judged(vec3 p){int c=modelCell(p);if(c<0)return 0;int f=texelFetch(cellI,texel(c),0).g;return (f&${SceneModelCells.FLAG.inside | SceneModelCells.FLAG.beyond})==0?0:(f&${SceneModelCells.FLAG.resolved})!=0?2:1;}
void main(){vec3 dx=dFdx(at3),dy=dFdy(at3);int own=modelCell(at3);int f=own<0?0:texelFetch(cellI,texel(own),0).g&255;
 int here=(f&${SceneModelCells.FLAG.inside | SceneModelCells.FLAG.beyond})==0?0:(f&${SceneModelCells.FLAG.resolved})!=0?2:1;
 if(here>0)for(int k=0;k<4;k++){int there=judged(at3+(k==0?dx:k==1?-dx:k==2?dy:-dy));if(there>0&&there!=here){gl_FragColor=vec4(doiLine,1.);return;}}
 if((f&${SceneModelCells.FLAG.inside})==0&&(beyondOn==0||(f&${SceneModelCells.FLAG.beyond})==0))discard;
 vec2 v=modelValue(own,at3);if(v.y<.5)discard;
 float lg=logged==1?v.x:v.x>0.?log2(v.x)*.30102999566398120:scale.x;
 float at=clamp((lg-scale.x)/(scale.y-scale.x),0.,1.);
 vec3 rgb=texelFetch(band,ivec2(int(floor(at*scale.z+.5)),0),0).rgb;
 if((f&${SceneModelCells.FLAG.inside})==0)rgb*=mix(1.,.55,stippled(normalize(vn)));
 gl_FragColor=vec4(rgb,1.);}`;

    function create(kit: Kit, models: SceneModel[], shells: SceneBody[], scales: Record<string, ShellScaleLegend>, origin: Vec3, ground: Ground, changed: () => void) {
        let state: State = {model: "", clip: {mode: 0}, depth: null, beyond: false}, shapeKey = "", status = "";
        let drawn: {key: string; cells: Cells; mesh: InstanceType<typeof THREE.Mesh>; ranked: InstanceType<typeof THREE.Mesh>; uniforms: Record<string, {value: unknown}>} | null = null;
        // The models whose cells have arrived, and those that could not be read.
        const ready = new Map<string, Cells>(), failed = new Set<string>(), textures = new Map<string, Record<string, {value: unknown}>>();
        const modelOf = (key: string) => models.find(model => model.key === key) ?? null;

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
        /** The uniforms a model's section reads its cells and colours from, on the graphics card
            while the model is drawn (a licence-wide model's take some tens of megabytes). */
        function uniformsOf(cells: Cells) {
            let made = textures.get(cells.model.key);
            if (made) return made;
            textures.forEach(held => { for (const uniform of Object.values(held)) (uniform.value as {dispose?: () => void})?.dispose?.(); });
            textures.clear();
            const data = SceneModelCells.gpu(cells), scale = scales[cells.model.scale];
            if (!scale?.band) throw new Error("The page holds no colour band for this model's scale");
            const band = SceneValueDrape.bytes(scale.band);
            made = {
                cellF: {value: texture(data.cellF, 4, data.width)}, cellI: {value: texture(data.cellI, 4, data.width)},
                cellNodes: {value: texture(data.nodes, 1, data.width)}, cellLists: {value: texture(data.lists, 1, data.width)},
                band: {value: texture(band, 3, band.length / 3)},
                tree: {value: [...cells.origin, cells.finest]}, treeRoots: {value: cells.roots}, treeDepth: {value: cells.depth},
                scale: {value: [Math.log10(scale.minimum), Math.log10(scale.maximum), band.length / 3 - 1]},
                logged: {value: cells.model.log ? 1 : 0}, beyondOn: {value: 0}, doiLine: {value: kit.style.doi_line},
            };
            textures.set(cells.model.key, made);
            return made;
        }
        /** The octree's box, scene-relative: its lowest and highest corners. */
        function box(cells: Cells): [Vec3, Vec3] {
            const span = 2 ** cells.depth * cells.finest, o = cells.origin;
            return [o, [o[0] + cells.roots[0] * span, o[1] + cells.roots[1] * span, o[2] + cells.roots[2] * span]];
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
            const uniforms = uniformsOf(cells), shader = fragment(kit.stipple);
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
            try { install(cells); } catch (error) { failed.add(model.key); release(); status = say(String((error as Error).message || error)); return; }
            if (drawn) drawn.uniforms["beyondOn"]!.value = state.beyond && model.beyond_doi ? 1 : 0;
            status = drawn ? "" : say("The section does not cross this model.");
        }
        /** The model's value the section draws at a point on it (scene-relative), or null where
            it draws none. */
        function valueAt(point: Vec3) {
            if (!drawn) return null;
            const cells = drawn.cells, own = SceneModelCells.locate(cells, point), flags = own >= 0 ? cells.flags[own] : 0;
            const shown = flags & SceneModelCells.FLAG.inside || state.beyond && cells.model.beyond_doi && flags & SceneModelCells.FLAG.beyond;
            return shown ? SceneModelCells.valueAt(cells, point) : null;
        }
        /** What the section shows at a point on it (scene-relative): the model's value there, as
            drawn, and whether it lies beyond the model's depth of investigation. */
        function reading(point: Vec3) {
            const value = valueAt(point);
            if (!drawn || value === null) return "";
            const model = drawn.cells.model, own = SceneModelCells.locate(drawn.cells, point);
            const text = `${SceneModelCells.title(model, shells)}: ${Number(value.toPrecision(3)).toLocaleString("en-US", {maximumFractionDigits: 8})} ${model.unit}`;
            return drawn.cells.flags[own]! & SceneModelCells.FLAG.inside ? text : `${text} · ${say("below the depth of investigation")}`;
        }
        return {sync, reading, valueAt, covers: (point: Vec3) => valueAt(point) !== null, status: () => status, drawn: () => drawn?.key ?? ""};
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
