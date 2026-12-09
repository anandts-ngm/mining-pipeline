// scene_volume.js is generated from scene_volume.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* A 3-D model drawn whole as its cells at or above a cutoff the reader moves (Volume), from the
   model's own cells (SceneModelCells). Each cell is drawn as it is: a cube at its own size and
   place in the octree, in the colour of its own value on the model's own 2nd-98th percentile
   stretch in its palette's full colour, as a section of it is, or, while the reader asks for it,
   on its quantity's fixed shell scale (SceneModelCells.colouring), lit as the solids are. Nothing is interpolated or smoothed: the volume is the model's cells, and
   moving the cutoff adds or takes away whole cells.

   It draws the cells the view's shells are drawn from, those its solids hold (inside the depth of
   investigation, under the ground, above the core depth, in the footprint, above the sensitivity
   floor and not held at a bound of the inversion), solid, and those held by every limit but the
   depth of investigation, faint, as the shells' own cells beyond it are. The cells are kept in
   order of value, highest first, so a cutoff draws the first of them and moves with no work but
   counting. The count of cells and the cubic metres they fill are the model's cells, not a
   tonnage, a grade or a resource (the JORC Code), and the page says so. The presets are the
   levels the model's shells are drawn at, each named as its shell is. */
const SceneVolume = (() => {
    type Kit = ReturnType<typeof SceneThree.create>["layers"];
    type Cells = Awaited<ReturnType<typeof SceneModelCells.load>>;
    type Instanced = InstanceType<typeof THREE.InstancedMesh>;
    /** One part of a volume: the cells inside the depth of investigation, or those beyond it: in
        order of value, highest first, each value, the cubic metres the cells up to each fill,
        and the meshes drawing them lit and, as its twin, the solid part's depth for the
        see-through pass or the faint part's mark in the stencil. */
    type Part = {order: Int32Array; values: Float64Array; filled: Float64Array; mesh: Instanced; twin: Instanced};
    /** What is drawn: the model (its key, or "" for none), its cutoff (null for its lowest
        shell's level) and whether its cells are coloured on its own stretch or its shells'
        scale. */
    type State = {model: string; cutoff: number | null; stretched: boolean};


    const say = SceneI18n.t, format = SceneI18n.format, escape = SceneI18n.escapeHTML;
    // A cube a metre a side about its centre, each face with its own corners and normal.
    const FACES: [number, number, number][] = [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]];
    // The cutoff slider's steps between the model's least and greatest value held, in log10.
    const STEPS = 1000;
    const DEPTH_VERTEX = "void main(){vec4 p=vec4(position,1.);\n#ifdef USE_INSTANCING\np=instanceMatrix*p;\n#endif\ngl_Position=projectionMatrix*modelViewMatrix*p;}";

    function cube() {
        const positions: number[] = [], normals: number[] = [], index: number[] = [];
        for (const n of FACES) {
            const axis = n.findIndex(v => v !== 0), u = [0, 0, 0], w = [0, 0, 0];
            u[(axis + 1) % 3] = 1; w[(axis + 2) % 3] = 1;
            const base = positions.length / 3;
            for (const [a, b] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) {
                positions.push(...[0, 1, 2].map(k => (n[k] + a * u[k] + b * w[k]) / 2));
                normals.push(...n);
            }
            index.push(base, base + 1, base + 2, base, base + 2, base + 3);
        }
        const made = new THREE.BufferGeometry();
        made.setAttribute("position", new THREE.BufferAttribute(new Float32Array(positions), 3));
        made.setAttribute("normal", new THREE.BufferAttribute(new Float32Array(normals), 3));
        made.setIndex(new THREE.BufferAttribute(new Uint16Array(index), 1));
        return made;
    }

    /** The cells of ``cells`` that hold a value and carry ``flag``, highest value first. */
    function ordered(cells: Cells, flag: number) {
        const picked: number[] = [];
        for (let c = 0; c < cells.count; c++) if (cells.flags[c] & flag && cells.flags[c] & SceneModelCells.FLAG.value) picked.push(c);
        return Int32Array.from(picked.sort((a, b) => cells.values[b] - cells.values[a] || a - b));
    }
    /** How many of ``values`` (highest first) are at or above ``cutoff``. */
    function countAbove(values: Float64Array, cutoff: number) {
        let low = 0, high = values.length;
        while (low < high) { const middle = (low + high) >> 1; if (values[middle] >= cutoff) low = middle + 1; else high = middle; }
        return low;
    }
    /** The cells at or above ``cutoff`` and the cubic metres they fill, counted from the model's
        own cells, of those inside the depth of investigation, or beyond it. */
    function measure(cells: Cells, cutoff: number, flag: number = SceneModelCells.FLAG.inside) {
        let count = 0, cubic = 0;
        for (let c = 0; c < cells.count; c++) {
            if (!(cells.flags[c] & flag) || !(cells.flags[c] & SceneModelCells.FLAG.value) || !(cells.values[c] >= cutoff)) continue;
            count++; cubic += (cells.finest * 2 ** cells.level[c]) ** 3;
        }
        return {count, cubic};
    }
    /** The levels a model's shells are drawn at, lowest first: each its shell's name, its value in
        the scale's unit, and what it is. */
    function presets(model: SceneModel, shells: SceneBody[]) {
        const found = new Map<number, {name: string; value: number; basis: string}>();
        for (const body of shells) {
            if (body.scope !== model.scope || String(body.quantity || "").toLowerCase() !== model.quantity || body.certainty || body.deposit) continue;
            const value = body.scale_value ?? Number(body.level);
            if (!(value > 0) || found.has(value)) continue;
            const basis = body.level_kind === "absolute"
                ? model.quantity === "chargeability" ? say("the chargeable threshold the run recorded for the fit") : say("a fixed level, the same in every model of the quantity")
                : body.percentile != null ? format("the {0}th percentile of the model over the ground its run took it on", Math.round(body.percentile)) : say("the level its run drew the shell at");
            found.set(value, {name: SceneInspection.shellName(body), value, basis});
        }
        return [...found.values()].sort((a, b) => a.value - b.value);
    }
    const grouped = (value: number) => Math.round(value).toLocaleString("en-US");
    const shown = (value: number) => Number(value.toPrecision(3)).toLocaleString("en-US", {maximumFractionDigits: 8});

    function create(kit: Kit, models: SceneModel[], shells: SceneBody[], scales: Record<string, ShellScaleLegend>, origin: Vec3, changed: () => void) {
        let state: State = {model: "", cutoff: null, stretched: true}, status = "";
        let built: {key: string; cells: Cells; inside: Part; beyond: Part | null; low: number; high: number; colouring: string} | null = null;
        const ready = new Map<string, Cells>(), failed = new Set<string>(), geometry = cube();
        const modelOf = (key: string) => models.find(model => model.key === key) ?? null;
        // A volume whose cells beyond the depth of investigation are drawn takes the see-through
        // pass, which draws them.
        kit.seen(() => !!built?.beyond?.mesh.visible);

        // The cells beyond the depth of investigation (``faint``) are laid in the see-through
        // pass at the view's faint share of full opacity, and mark the stencil so the ground over
        // the solids is laid over them as over the rest.
        function part(cells: Cells, flag: number, faint: boolean): Part {
            const order = ordered(cells, flag), n = order.length;
            const values = new Float64Array(n), filled = new Float64Array(n), matrices = new Float32Array(16 * Math.max(n, 1)), colours = new Float32Array(3 * Math.max(n, 1));
            let sum = 0;
            order.forEach((c, i) => {
                const side = cells.finest * 2 ** cells.level[c];
                values[i] = cells.values[c]; sum += side ** 3; filled[i] = sum;
                matrices.set([side, 0, 0, 0, 0, side, 0, 0, 0, 0, side, 0, cells.centre[3 * c], cells.centre[3 * c + 1], cells.centre[3 * c + 2], 1], 16 * i);
            });
            const lit = kit.stencil(kit.bodyMaterial({colour: [1, 1, 1], glow: [0, 0, 1], stripes: false, see: faint}), kit.MARKED, kit.MARKED);
            if (faint) (lit.userData.own as {alpha: {value: number}}).alpha.value = kit.faint.beyond;
            const other = kit.stencil(kit.material(DEPTH_VERTEX, "void main(){gl_FragColor=vec4(0.);}", {}, faint ? {colorWrite: false, depthWrite: false} : {colorWrite: false}), kit.MARKED, kit.MARKED);
            const mesh = new THREE.InstancedMesh(geometry, lit, Math.max(n, 1)), twin = new THREE.InstancedMesh(geometry, other, Math.max(n, 1));
            mesh.instanceMatrix.array.set(matrices); mesh.instanceMatrix.needsUpdate = true;
            mesh.instanceColor = new THREE.InstancedBufferAttribute(colours, 3);
            twin.instanceMatrix = mesh.instanceMatrix;
            for (const made of [mesh, twin]) { made.frustumCulled = false; made.count = 0; }
            if (faint) { kit.add(mesh, "", kit.ORDER.solid, kit.LAYER.see); kit.add(twin, "", kit.ORDER.mark, kit.LAYER.first); }
            else { kit.add(mesh, "", kit.ORDER.solid, kit.LAYER.first); kit.add(twin, "", kit.ORDER.solid, kit.LAYER.ranked); }
            return {order, values, filled, mesh, twin};
        }
        /** Colours each cell of a part by its value on ``colouring``. */
        function paint(made: Part, cells: Cells, colouring: Colouring) {
            const colours = made.mesh.instanceColor!.array as Float32Array;
            made.order.forEach((c, i) => colours.set(SceneModelCells.colourOf(colouring, cells.values[c]).map(kit.toLinear), 3 * i));
            made.mesh.instanceColor!.needsUpdate = true;
        }
        /** Colours the volume on its own stretch or its shells' scale, as ``state`` asks. */
        function recolour() {
            if (!built) return;
            const colouring = SceneModelCells.colouring(built.cells.model, scales, state.stretched);
            if (!colouring) throw new Error("The page holds no colour band for this model's scale");
            if (built.colouring === colouring.key) return;
            for (const made of [built.inside, built.beyond]) if (made) paint(made, built.cells, colouring);
            built.colouring = colouring.key;
        }
        function release() {
            if (!built) return;
            for (const made of [built.inside, built.beyond]) {
                if (!made) continue;
                for (const mesh of [made.mesh, made.twin]) { kit.remove(mesh); (mesh.material as {dispose: () => void}).dispose(); mesh.dispose(); }
            }
            built = null;
        }
        function install(cells: Cells) {
            if (built?.key === cells.model.key) return;
            release();
            const inside = part(cells, SceneModelCells.FLAG.inside, false), found = part(cells, SceneModelCells.FLAG.beyond, true), beyond = found.order.length ? found : null;
            if (!beyond) for (const mesh of [found.mesh, found.twin]) { kit.remove(mesh); (mesh.material as {dispose: () => void}).dispose(); mesh.dispose(); }
            // The slider runs from the least value above nought the volume can draw to the greatest.
            let low = Infinity, high = 0;
            for (const made of [inside, beyond]) if (made) for (const value of made.values) if (value > 0) { low = Math.min(low, value); high = Math.max(high, value); }
            if (!(high > 0)) { low = 1; high = 10; } else if (!(high > low)) high = low * 10;
            built = {key: cells.model.key, cells, inside, beyond, low, high, colouring: ""};
        }
        /** The cutoff drawn: the reader's, else the model's lowest shell level, else its least
            value held. */
        function cutoff() {
            if (!built) return NaN;
            if (state.cutoff !== null) return state.cutoff;
            return presets(built.cells.model, shells)[0]?.value ?? built.low;
        }
        function apply() {
            if (!built) return;
            const at = cutoff();
            for (const made of [built.inside, built.beyond]) {
                if (!made) continue;
                const count = countAbove(made.values, at);
                made.mesh.count = made.twin.count = count;
                made.mesh.visible = made.twin.visible = count > 0;
            }
        }
        /** Draws what ``next`` asks for before the frame is drawn; a model whose cells have not
            arrived is read, and drawn once they have (``changed``). */
        function sync(next: State) {
            state = next;
            const model = modelOf(state.model);
            if (!model) { release(); status = ""; return; }
            if (failed.has(model.key)) { release(); status = say("The model's cells could not be read."); return; }
            const cells = ready.get(model.key);
            if (!cells) {
                release(); status = say("Reading the model's cells…");
                SceneModelCells.load(model, origin).then(arrived => { ready.set(model.key, arrived); }, () => { failed.add(model.key); }).then(changed);
                return;
            }
            try { install(cells); recolour(); } catch (error) { failed.add(model.key); release(); status = say(String((error as Error).message || error)); return; }
            status = "";
            apply();
        }
        /** What the volume holds at its cutoff: the cells drawn inside the depth of investigation,
            the cubic metres they fill and the least and greatest of their values, and, where the
            model has any, the cells beyond it and the cubic metres they fill. */
        function summary() {
            if (!built) return null;
            const at = cutoff(), inside = countAbove(built.inside.values, at);
            const beyond = built.beyond ? countAbove(built.beyond.values, at) : null;
            return {cutoff: at, cells: inside, cubic: inside ? built.inside.filled[inside - 1]! : 0,
                least: inside ? built.inside.values[inside - 1]! : null, greatest: inside ? built.inside.values[0]! : null,
                beyondCells: beyond, beyondCubic: beyond ? built.beyond!.filled[beyond - 1]! : beyond === null ? null : 0};
        }
        /** The panel's contents: the model, the cutoff on a logarithmic slider between the least
            and greatest value drawn, the shells' levels to set it to, what the chosen level is,
            and what the volume holds. ``chosen`` is called with the model chosen or the cutoff
            moved, and whether the panel is to be drawn again: the slider updates the volume as it
            moves, without drawing the panel again. */
        function panel(box: HTMLElement, chosen: (next: Partial<State>, again: boolean) => void) {
            const model = modelOf(state.model);
            let html = `<b>${escape(say("Volume"))}</b><label>${escape(say("Model"))} <select id="volume-model">${SceneSection.options(models, shells, state.model, "None")}</select><span></span></label>`;
            if (model && built?.key === model.key) {
                const lo = Math.log10(built.low), hi = Math.log10(built.high), at = cutoff();
                const step = Math.round(Math.max(0, Math.min(1, hi > lo ? (Math.log10(at) - lo) / (hi - lo) : 0)) * STEPS);
                html += `<label>${escape(say("Cutoff"))} <input id="volume-cutoff" type="range" min="0" max="${STEPS}" step="1" value="${step}"><span>${escape(`${shown(at)} ${model.unit}`)}</span></label>`;
                const levels = presets(model, shells);
                if (levels.length) html += `<div id="volume-presets">${levels.map((level, k) => `<button type="button" data-level="${k}" aria-pressed="${level.value === at}" data-tip="${escape(level.basis)}">${escape(level.name)}</button>`).join("")}</div>`;
                const picked = levels.find(level => level.value === at);
                html += `<div id="volume-basis">${escape(picked ? `${picked.name}: ${picked.basis}` : say("A cutoff of the reader's own."))}</div><dl id="volume-summary"></dl>`;
                html += `<div class="note">${escape(say("The cells and cubic metres are the model's cells at or above the cutoff, each at its own size: not a tonnage, a grade or a resource."))}</div>`;
                // One stretch a model, so a section and a volume of it give one value one colour.
                html += `<div class="note">${escape(say("Cells above the model's 98th percentile take its stretch's top colour, as its sections draw them: they are its extreme cells, told apart by switching Stretch each section off in the legend."))}</div>`;
            } else if (status) html += `<div class="note">${escape(status)}</div>`;
            box.innerHTML = html;
            box.querySelector<HTMLSelectElement>("#volume-model")!.addEventListener("change", event => chosen({model: (event.target as HTMLSelectElement).value, cutoff: null}, true));
            const slider = box.querySelector<HTMLInputElement>("#volume-cutoff");
            if (slider && built) {
                const lo = Math.log10(built.low), hi = Math.log10(built.high);
                slider.addEventListener("input", () => {
                    const value = Number((10 ** (lo + (hi - lo) * Number(slider.value) / STEPS)).toPrecision(3));
                    state.cutoff = value; slider.nextElementSibling!.textContent = `${shown(value)} ${model!.unit}`;
                    box.querySelectorAll("#volume-presets button").forEach(button => button.setAttribute("aria-pressed", "false"));
                    box.querySelector("#volume-basis")!.textContent = say("A cutoff of the reader's own.");
                    apply(); facts(box); chosen({cutoff: value}, false);
                });
                box.querySelectorAll<HTMLButtonElement>("#volume-presets button").forEach(button => button.addEventListener("click", () => {
                    const level = presets(model!, shells)[Number(button.dataset.level)]!;
                    chosen({cutoff: level.value}, true);
                }));
            }
            facts(box);
        }
        function facts(box: HTMLElement) {
            const list = box.querySelector("#volume-summary"), held = summary();
            if (!list || !held) return;
            const row = (key: string, value: string) => `<dt>${escape(say(key))}</dt><dd>${escape(value)}</dd>`;
            const unit = built!.cells.model.unit;
            let html = row("Cells", grouped(held.cells)) + row("Volume", `${grouped(held.cubic)} m³`);
            if (held.least !== null && held.greatest !== null) html += row("Values drawn", `${shown(held.least)}–${shown(held.greatest)} ${unit}`);
            if (held.beyondCells !== null) html += row("Beyond the depth of investigation (faint)", format("{0} cells, {1} m³", grouped(held.beyondCells), grouped(held.beyondCubic ?? 0)));
            list.innerHTML = html;
        }
        return {sync, panel, summary, status: () => status, drawn: () => built?.key ?? "", presets: (key: string) => { const model = modelOf(key); return model ? presets(model, shells) : []; }};
    }

    return {create, measure, presets, countAbove};
})();
