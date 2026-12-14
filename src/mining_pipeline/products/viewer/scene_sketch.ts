// scene_sketch.js is generated from scene_sketch.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The hole sketch (the owner's approval of 8 December 2026). A geologist places a collar on the
   ground, turns and tilts a straight hole and sets its length, and the panel previews what the
   hole would pass through: each shell and deposit body shown that it crosses, with the depths in
   and out along the hole and vertically below the collar, and which parts of each crossing lie
   within and beyond the depth of investigation its model was judged to, as the view draws the
   cells beyond faint. The crossings are read from the model cells the view draws each shown
   body as (the engine's crossings of each one's cells, SceneEngineApi.cross); they are not a
   score. The panel also says whether the hole passes or breaks each rule its drill calculation
   holds a hole to that the view can read, with the calculation's own values: whether a rig the
   calculation declared drills the hole (scene_sites.collar_rules, the bounds of Rig.accepts)
   and whether the hole stands inside the licence, read as the calculation reads its boundary
   (``covers``); the collar's slope is the calculation's to read, and the panel gives its limit.
   Every rule and crossing is read of the hole as the download writes it. The
   calculation read is the one whose proposed holes are aimed at the region the hole names. The
   sketched holes are downloaded as the list the drill calculation reads under
   ``designs.declared`` (drill_declared.check_declared), which scores each as it scores its own
   designs on the region the hole names, of any tier. Positions here are absolute: the licence's
   grid (the page's EPSG), in metres. */
const SceneSketch = (() => {
    const say = SceneI18n.t, format = SceneI18n.format, escapeHTML = SceneI18n.escapeHTML;
    // The keys every declared hole states (drill_declared.DECLARED_HOLE_KEYS, held equal to
    // Python's by tests/test_scene_sketch.py), after which the export writes the region the hole
    // is aimed at and its basis.
    const HOLE_KEYS = ["hole_id", "easting", "northing", "azimuth_deg", "dip_deg", "length_m"] as const;
    // A sketched hole is drawn in dashes this long, with gaps as long, so its trace reads as a
    // sketch rather than a design and counts off the calculation's 10 m logging bins.
    const DASH_M = 10;
    // A new hole points north at the rig's usual -60 degrees until it is aimed or turned.
    const NEW_HOLE = {azimuth_deg: 0, dip_deg: -60, length_m: 200};

    type Hole = {hole_id: string; easting: number; northing: number; azimuth_deg: number; dip_deg: number; length_m: number; region_id: string; basis: string};
    /** How far the view's record vouches for the cells of a part of a crossing: within or beyond
        the depth of investigation its model was judged to (a shell's cells, judged in the view's
        record, ``inside_doi_basis``); judged by the run that formed the body, which kept only the
        cells its own rules admit and whose record carries no judgement of each cell (a
        deposit-hypothesis body or a coincidence volume); or not judged at all. */
    type Support = "within" | "beyond" | "upstream" | "unjudged";
    /** A crossing: a body's whole stretch along the hole, in metres along it and below the
        collar, and its parts, which add up to it, each of one kind of support. */
    type Crossing = {key: string; name: string; from_m: number; to_m: number; vertical_from_m: number; vertical_to_m: number;
        parts: {from_m: number; to_m: number; support: Support}[]};
    type Options = {
        scene: SceneDocument;
        canvas: HTMLCanvasElement;
        /** The toolbar's button and the panel it opens. */
        button: HTMLElement;
        panel: HTMLElement;
        /** What the view draws under a point on the screen, among the layers ``accept`` takes. */
        pick: (x: number, y: number, accept?: (key: string) => boolean) => ScenePick | null;
        /** The RL of the view's ground at an easting and northing; null where the view has none. */
        ground: (east: number, north: number) => number | null;
        engine: () => SceneEngineApi;
        /** A shell's or deposit body's name as the view gives it, by its key. */
        name: (key: string) => string;
        /** Something the view draws changed: the page draws again. */
        changed: () => void;
        /** The sketch opened: the page closes the tool that shares its clicks. */
        opened: () => void;
    };

    /** The unit vector a hole runs along from its collar, east, north and up, for a grid azimuth
        and a dip negative down: planning.directions with the inclination -dip. */
    function direction(azimuth: number, dip: number): Vec3 {
        const a = azimuth * Math.PI / 180, d = dip * Math.PI / 180;
        return [Math.sin(a) * Math.cos(d), Math.cos(a) * Math.cos(d), Math.sin(d)];
    }
    /** Each body's stretches along a hole ``length`` metres long dipping ``dip`` (negative down)
        from its collar, nearest first, from the line's crossings of the bodies' cells (``hits``,
        SceneEngineApi.cross) and the bodies' records (``bodies``, by their index), each named by
        ``name``: cut where the hole ends, a part shorter than SceneCellBodies.CONTACT_M left out. */
    function stretches(hits: SceneLineHit[], bodies: SceneBody[], length: number, dip: number, name: (key: string) => string): Crossing[] {
        const down = Math.sin(-dip * Math.PI / 180), rows: Crossing[] = [];
        for (const hit of hits) for (const stretch of hit.stretches) {
            const parts = stretch.parts.filter(part => part.from < length)
                .map(part => ({from_m: part.from, to_m: Math.min(part.to, length), support: supportOf(bodies[hit.body], part.beyond)}))
                .filter(part => part.to_m - part.from_m >= SceneCellBodies.CONTACT_M);
            if (!parts.length) continue;
            const from = parts[0].from_m, to = parts[parts.length - 1].to_m;
            rows.push({key: hit.key, name: name(hit.key), from_m: from, to_m: to, vertical_from_m: from * down, vertical_to_m: to * down, parts});
        }
        return rows.sort((a, b) => a.from_m - b.from_m);
    }
    function supportOf(body: SceneBody | undefined, beyond: boolean): Support {
        if (beyond) return "beyond";
        if (body?.inside_doi_basis) return "within";
        return body?.deposit || body?.coincidence ? "upstream" : "unjudged";
    }
    function supportWords(support: Support) {
        if (support === "within") return say("within the depth of investigation");
        if (support === "beyond") return say("beyond the depth of investigation");
        return support === "upstream" ? say("judged by the run that formed the body") : say("not judged in this view");
    }
    /** What a crossing's row says of its support: its one kind, or each part's kind and its
        metres along the hole. */
    function support(row: Crossing) {
        return row.parts.length === 1 ? supportWords(row.parts[0].support)
            : row.parts.map(part => `${supportWords(part.support)}: ${fixed(part.from_m)}–${fixed(part.to_m)}`).join("; ");
    }
    const fixed = (value: number, places = 1) => value.toLocaleString("en-US", {minimumFractionDigits: places, maximumFractionDigits: places});

    /** The sign of the turn from ``a`` to ``b`` to ``c`` in plan: 1 to the left, -1 to the
        right, 0 on one line, exact for the numbers given, as the drill calculation's geometry
        library (GEOS) decides it, so a trace through a corner of the boundary or along one of
        its sides is read as the calculation reads it. Floating point decides where it can
        (Shewchuk, 1997: orient2d's first error bound, (3 + 16 eps) eps, eps = 2^-53); where it
        cannot, each number is made an integer over one power of two and the turn is multiplied
        out exactly. */
    function turn(a: ArrayLike<number>, b: ArrayLike<number>, c: ArrayLike<number>) {
        const left = (b[0] - a[0]) * (c[1] - a[1]), right = (b[1] - a[1]) * (c[0] - a[0]), det = left - right;
        if (Math.abs(det) > 3.3306690738754716e-16 * (Math.abs(left) + Math.abs(right))) return Math.sign(det);
        const values = [a[0], a[1], b[0], b[1], c[0], c[1]];
        if (!values.every(Number.isFinite)) return 0;
        const scaled = values.map(value => { let k = 0; while (!Number.isInteger(value)) { value *= 2; k++; } return [value, k] as const; });
        const shift = Math.max(...scaled.map(([, k]) => k));
        const [ax, ay, bx, by, cx, cy] = scaled.map(([value, k]) => BigInt(value) << BigInt(shift - k));
        const exact = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
        return exact > 0n ? 1 : exact < 0n ? -1 : 0;
    }
    /** Whether ``r`` lies on the side from ``p`` to ``q``, its ends included. */
    const onSide = (p: number[], q: number[], r: ArrayLike<number>) => turn(p, q, r) === 0
        && Math.min(p[0], q[0]) <= r[0] && r[0] <= Math.max(p[0], q[0]) && Math.min(p[1], q[1]) <= r[1] && r[1] <= Math.max(p[1], q[1]);
    /** Whether the rings hold a point in plan, their sides and corners included, by the even-odd
        rule over all of them, so a ring inside another is a hole in it, as the drill
        calculation's boundary ``covers`` a point. */
    function covered(rings: number[][][], p: ArrayLike<number>) {
        let odd = false;
        for (const ring of rings) for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
            const a = ring[j], b = ring[i];
            if (onSide(a, b, p)) return true;
            // The side crosses the line east of the point: told by the turn, so exactly.
            if ((a[1] > p[1]) !== (b[1] > p[1]) && turn(a, b, p) * (b[1] - a[1]) > 0) odd = !odd;
        }
        return odd;
    }
    /** Whether the rings hold the straight line from ``a`` to ``b`` in plan, every point of it,
        the rings' sides and corners included and their holes not, as the drill calculation's
        ``inside_boundary`` asks of a hole's line from collar to toe (planning.declared_design:
        the boundary ``covers`` it). The line is cut where it meets a side or a corner; each piece
        between two cuts lies wholly inside, wholly outside or along a side, so it is held where
        it runs along a side or its middle is held. */
    function covers(rings: number[][][], a: ArrayLike<number>, b: ArrayLike<number>) {
        if (!covered(rings, a) || !covered(rings, b)) return false;
        const d = [b[0] - a[0], b[1] - a[1]], square = d[0] ** 2 + d[1] ** 2;
        if (!square) return true;
        const at = (p: number[]) => ((p[0] - a[0]) * d[0] + (p[1] - a[1]) * d[1]) / square;
        const cuts = [0, 1], along: number[][] = [];
        for (const ring of rings) for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
            const p = ring[j], q = ring[i], tp = turn(a, b, p), tq = turn(a, b, q);
            if (tp === 0 && tq === 0) {
                const ends = [at(p), at(q)].sort((x, y) => x - y);
                cuts.push(...ends); along.push(ends);
            } else if (tp * tq <= 0 && turn(p, q, a) * turn(p, q, b) <= 0) {
                const r = [q[0] - p[0], q[1] - p[1]];
                cuts.push(tp === 0 ? at(p) : tq === 0 ? at(q) : ((p[0] - a[0]) * r[1] - (p[1] - a[1]) * r[0]) / (d[0] * r[1] - d[1] * r[0]));
            }
        }
        const kept = cuts.filter(t => t >= 0 && t <= 1).sort((x, y) => x - y);
        for (let k = 1; k < kept.length; k++) {
            const s = kept[k - 1], e = kept[k], m = (s + e) / 2;
            if (e <= s || along.some(([low, high]) => low <= s && e <= high)) continue;
            if (!covered(rings, [a[0] + d[0] * m, a[1] + d[1] * m])) return false;
        }
        return true;
    }
    /** Where a hole, as the download writes it, stands against the licence's rings: ``none``
        where the view has no rings, ``collar`` where its collar lies outside them, ``trace``
        where its trace leaves them in plan, else ``inside``, as the drill calculation's
        ``inside_boundary`` reads the hole it is given. */
    function licence(rings: number[][][], hole: Hole): "none" | "collar" | "trace" | "inside" {
        if (!rings.length) return "none";
        const w = declared([hole])[0], v = direction(w.azimuth_deg, w.dip_deg), collar = [w.easting, w.northing];
        if (!covered(rings, collar)) return "collar";
        return covers(rings, collar, [collar[0] + v[0] * w.length_m, collar[1] + v[1] * w.length_m]) ? "inside" : "trace";
    }
    const round = (value: number, places: number) => { const f = 10 ** places; return Math.round(value * f) / f; };
    /** What keeps each rig from drilling a hole, as Rig.accepts (contracts.py) reads it: its
        inclination below horizontal, rounded as the calculation rounds it, must lie from the
        rig's least to its greatest, and its length be more than none and no more than the rig
        drills at its run's core size. A rig kept by nothing drills the hole. */
    function rigsFor(rigs: SceneRig[], dip: number, length: number) {
        const inclination = round(-dip, 6);
        return rigs.map(rig => ({rig, flatter: inclination < rig.minimum_inclination_deg, steeper: inclination > rig.maximum_inclination_deg,
            longer: !(Number.isFinite(length) && length > 0 && length <= rig.depth_limit_m)}));
    }
    /** The holes as the drill calculation reads them under ``designs.declared``: its keys in its
        order, then the region each is aimed at and its basis; positions to the centimetre and
        angles to a hundredth of a degree. */
    function declared(holes: Hole[]) {
        return holes.map(hole => ({hole_id: hole.hole_id.trim(), easting: round(hole.easting, 2), northing: round(hole.northing, 2),
            azimuth_deg: round(hole.azimuth_deg, 2), dip_deg: round(hole.dip_deg, 2), length_m: round(hole.length_m, 2),
            region_id: hole.region_id.trim(), basis: hole.basis.trim()}));
    }

    function install(options: Options) {
        const S = options.scene, O = S.origin, {canvas, button, panel} = options;
        const rings = S.boundary || [];
        // Only a view drawn in a licence's grid can sketch a hole its drill calculation reads.
        const offered = S.epsg != null && S.coordinate_mode !== "local_hole";
        button.hidden = !offered;
        // The regions the view's proposed holes are aimed at, of every tier (a target volume, a
        // near miss, a deposit-hypothesis body or the best exploration ground), each with its
        // drill calculation: the regions a sketched hole can name, besides any other the reader
        // types.
        const regions = [...new Map((S.drillholes || []).flatMap(h => h.proposal
            ? [[`${h.proposal.region_id}\n${h.proposal.drill_run}`, {region: h.proposal.region_id, run: h.proposal.drill_run}] as const] : [])).values()];
        const rules = S.collar_rules || [];
        /** The drill calculation a hole is read by: the first of those whose proposed holes are
            aimed at the region it names; none where none is. */
        function ruling(h: Hole): SceneCollarRules | null {
            const named = new Set(regions.filter(r => r.region === h.region_id.trim()).map(r => r.run));
            return rules.find(r => named.has(r.run_id)) ?? null;
        }
        let open = false, holes: Hole[] = [], current = -1, mode: "collar" | "move" | "aim" | null = null, message = "", press: number[] | null = null;
        let previewKey = "";
        const hole = () => holes[current] ?? null;
        // The hole as the download writes it (positions to the centimetre, angles and length to
        // a hundredth), which the view draws, reads crossings of and holds to the rules, as the
        // drill calculation will read it.
        const written = (h: Hole): Hole => ({...h, ...declared([h])[0]});
        const collarOf = (h: Hole): Vec3 | null => { const z = options.ground(h.easting, h.northing); return z === null ? null : [h.easting, h.northing, z]; };
        const toeOf = (h: Hole, collar: Vec3): Vec3 => { const v = direction(h.azimuth_deg, h.dip_deg); return [0, 1, 2].map(k => collar[k] + v[k] * h.length_m) as Vec3; };
        const along = (h: Hole, collar: Vec3, metre: number): Vec3 => { const v = direction(h.azimuth_deg, h.dip_deg); return [0, 1, 2].map(k => collar[k] + v[k] * metre) as Vec3; };
        const nextId = () => { for (let n = holes.length + 1; ; n++) { const id = `SK-${String(n).padStart(2, "0")}`; if (!holes.some(h => h.hole_id === id)) return id; } };
        const today = () => new Date().toISOString().slice(0, 10);
        const basis = () => `Sketched in the 3-D view of ${S.project || S.title || "the licence"} (run ${S.run_id || "not recorded"}) on ${today()}.`;

        /** Each shown shell's and deposit body's stretches along a hole, nearest first, and how
            many shown are still loading. */
        function crossings(h: Hole, collar: Vec3): {rows: Crossing[]; pending: number} {
            const {hits, pending} = options.engine().cross(collar, direction(h.azimuth_deg, h.dip_deg));
            return {rows: stretches(hits, S.bodies, h.length_m, h.dip_deg, options.name), pending: pending.length};
        }
        /** What the engine draws of every sketched hole, its stretches inside the shown bodies
            included; the panel's preview follows. The holes are drawn only while the sketch is
            open, where the panel says what they are, and are kept for when it opens again. */
        function drawings(): SketchDrawing[] {
            if (!open || !holes.length) { preview(null); return []; }
            const out: SketchDrawing[] = [];
            let shown: ReturnType<typeof crossings> | null = null;
            holes.forEach((each, i) => {
                const h = written(each), collar = collarOf(h);
                if (!collar) return;
                const found = crossings(h, collar);
                if (i === current) shown = found;
                const toe = toeOf(h, collar);
                out.push({path: [collar, toe], dashes: SceneTools.dashes(collar, toe, DASH_M, DASH_M) as Vec3[][],
                    sleeves: found.rows.map(row => [along(h, collar, row.from_m), along(h, collar, row.to_m)]), current: i === current});
            });
            preview(shown);
            return out;
        }
        /** The label of each sketched hole: its id above its collar. */
        function labels() {
            return !open ? [] : holes.flatMap(h => { const collar = collarOf(written(h)); return collar ? [{text: h.hole_id, at: [collar[0], collar[1], collar[2] + 6] as Vec3}] : []; });
        }

        // A limit, a dip or a length as recorded: whole where it is whole.
        const plain = (value: number) => String(round(value, 2));
        const row = (label: string, value: string) => `<dt>${escapeHTML(label)}</dt><dd>${escapeHTML(value)}</dd>`;
        /** Each rule's reading for the hole as the download writes it: the row the preview gives
            it and the words the summary line says of it. */
        type Check = [row: string, summary: string];
        // The collar's slope is read by the calculation on its own terrain, which the view does
        // not carry: the panel gives the limit it will hold the collar to.
        function slopeCheck(r: SceneCollarRules | undefined): Check {
            if (!r) return [say("No drill calculation's proposed holes in this view are aimed at the region the hole names"), format("{0} not read", say("collar slope"))];
            return [format("Read by the drill calculation, which holds a collar to at most {0}°", plain(r.maximum_terrain_slope_deg)), format("{0} not read", say("collar slope"))];
        }
        function rigCheck(r: SceneCollarRules | undefined, hole: Hole): Check {
            if (!r || r.rigs === null) return [say("The view holds no record of the run's rigs"), format("{0} not read", say("rigs"))];
            if (!r.rigs.length) return [say("The run declared no rigs"), say("no rig declared")];
            const kept = rigsFor(r.rigs, hole.dip_deg, hole.length_m);
            const able = kept.filter(k => !k.flatter && !k.steeper && !k.longer).map(k => k.rig.name).join(", ");
            if (able) return [format("{0} drill it at {1}", able, r.core_size), format("drilled by {0}", able)];
            const why = kept.map(k => `${k.rig.name} ` + [k.flatter ? format("flatter than {0}°", plain(-k.rig.minimum_inclination_deg)) : "",
                k.steeper ? format("steeper than {0}°", plain(-k.rig.maximum_inclination_deg)) : "",
                k.longer ? (k.rig.depth_limit_m > 0 ? format("longer than its {0} m", plain(k.rig.depth_limit_m)) : format("drills no {0}", r.core_size)) : ""].filter(Boolean).join(", "));
            const line = format("None at {0}: {1}", r.core_size, why.join("; "));
            if (kept.every(k => k.flatter)) return [line, format("no rig can drill {0}° (flatter than {1}°)", plain(hole.dip_deg), plain(-Math.min(...r.rigs.map(rig => rig.minimum_inclination_deg))))];
            if (kept.every(k => k.steeper)) return [line, format("no rig can drill {0}° (steeper than {1}°)", plain(hole.dip_deg), plain(-Math.max(...r.rigs.map(rig => rig.maximum_inclination_deg))))];
            if (kept.every(k => k.longer)) return [line, format("no rig can drill {0} m of {1} (at most {2} m)", plain(hole.length_m), r.core_size, plain(Math.max(...r.rigs.map(rig => rig.depth_limit_m))))];
            return [line, format("no rig can drill {0}° and {1} m", plain(hole.dip_deg), plain(hole.length_m))];
        }
        function licenceCheck(hole: Hole): Check {
            const where = licence(rings, hole);
            if (where === "none") return [say("No licence boundary in this view"), say("no licence boundary in this view")];
            if (where === "collar") return [say("Collar outside the licence"), say("collar outside the licence")];
            return where === "inside" ? [say("Collar inside; the whole trace inside in plan"), say("inside the licence")]
                : [say("Collar inside; the trace leaves the licence in plan"), say("the trace leaves the licence")];
        }
        // The preview of the hole being edited and the summary line before the download, written
        // again only when they read differently.
        function preview(found: {rows: Crossing[]; pending: number} | null) {
            const h = hole(), box = panel.querySelector<HTMLElement>("#sketch-preview"), verdict = panel.querySelector<HTMLElement>("#sketch-verdict");
            if (!open || !box) return;
            let html = "", summary = "";
            const w = h && written(h), collar = w && collarOf(w);
            if (w && !collar) html = `<p>${escapeHTML(say("No ground at the collar in this view"))}</p>`;
            else if (w && collar) {
                const r = ruling(w) ?? undefined;
                const checks = [slopeCheck(r), rigCheck(r, w), licenceCheck(w)];
                let rows = row(say("Drill calculation"), !r ? say("No drill calculation's proposed holes in this view are aimed at the region the hole names")
                    : format("{0}, whose region the hole is aimed at", r.run_id));
                rows += row(say("Collar RL"), format("{0} m on the view's ground", fixed(collar[2])));
                const labels = [say("Collar slope"), say("Rigs"), say("Licence boundary")];
                checks.forEach(([text], k) => { rows += row(labels[k], text); });
                html = `<dl>${rows}</dl>`;
                summary = `<b>${escapeHTML(format("As sketched: {0}.", checks.map(([, words]) => words).join(", ")))}</b>`;
                if (found?.rows.length) {
                    html += `<table><thead><tr><th>${escapeHTML(say("Shell or body"))}</th><th>${escapeHTML(say("Along the hole, m"))}</th><th>${escapeHTML(say("Vertical depth, m"))}</th>`
                        + `<th>${escapeHTML(say("Depth of investigation"))}</th></tr></thead><tbody>`
                        + found.rows.map(c => `<tr data-key="${escapeHTML(c.key)}"><td>${escapeHTML(c.name)}</td><td>${fixed(c.from_m)}–${fixed(c.to_m)}</td><td>${fixed(c.vertical_from_m)}–${fixed(c.vertical_to_m)}</td>`
                            + `<td>${escapeHTML(support(c))}</td></tr>`).join("")
                        + "</tbody></table>";
                    const kinds = new Set(found.rows.flatMap(c => c.parts.map(part => part.support)));
                    if (kinds.has("beyond")) html += `<p class="note">${escapeHTML(say("A stretch beyond the depth of investigation lies in cells the readings constrain too weakly to draw as a body, which the view draws faint."))}</p>`;
                    if (kinds.has("upstream")) html += `<p class="note">${escapeHTML(say("A deposit-hypothesis body or coincidence volume carries no depth of investigation of its own cells: the run that formed it kept only the model cells its rules admit, and the view does not judge them again."))}</p>`;
                } else html += `<p>${escapeHTML(say("Crosses none of the shells and bodies shown."))}</p>`;
                if (found?.pending) html += `<p class="note">${escapeHTML(format("{0} shells or bodies shown are still loading and are not counted yet.", found.pending))}</p>`;
            }
            const key = `${SceneI18n.language}\n${html}\n${summary}`;
            if (key === previewKey) return;
            previewKey = key;
            box.innerHTML = html;
            if (verdict) verdict.innerHTML = summary;
        }

        function prompt() {
            if (message) return message;
            if (mode === "collar" || mode === "move") return say("Click the ground to place the collar.");
            if (mode === "aim") return say("Click a point to aim the hole at it, or set the angles below.");
            return say("Set the hole below, or aim it at a point.");
        }
        // The panel: the holes, the one being edited and its preview, and the download.
        function render() {
            button.setAttribute("aria-pressed", String(open));
            panel.hidden = !open;
            previewKey = "";
            if (!open) return;
            const h = hole();
            let html = `<div class="head"><b>${escapeHTML(say("Sketch a hole"))}</b><button type="button" class="button" id="sketch-new">${escapeHTML(say("New hole"))}</button>`
                + (h ? `<button type="button" class="button" id="sketch-remove">${escapeHTML(say("Remove"))}</button>` : "") + "</div>";
            html += `<div id="sketch-prompt">${escapeHTML(prompt())}</div>`;
            if (holes.length > 1) html += `<label>${escapeHTML(say("Hole"))} <select id="sketch-hole">${holes.map((each, i) => `<option value="${i}"${i === current ? " selected" : ""}>${escapeHTML(each.hole_id)}</option>`).join("")}</select></label>`;
            if (h) {
                const field = (id: string, label: string, value: string | number, type = "text", extra = "") =>
                    `<label>${escapeHTML(label)} <input id="sketch-${id}" type="${type}" value="${escapeHTML(value)}" ${extra}></label>`;
                const slider = (id: string, label: string, value: number, min: number, max: number, step: number, unit: string) =>
                    `<label class="angle">${escapeHTML(label)} <input id="sketch-${id}" type="range" min="${min}" max="${max}" step="${step}" value="${value}">`
                    + `<input id="sketch-${id}-value" type="number" min="${min}" max="${max}" step="any" value="${value}"><span>${unit}</span></label>`;
                html += field("id", say("Hole id"), h.hole_id)
                    + field("region", say("Drill region"), h.region_id, "text", `list="sketch-regions" autocomplete="off" spellcheck="false"`)
                    + `<datalist id="sketch-regions">${regions.map(r => `<option value="${escapeHTML(r.region)}">${escapeHTML(r.run)}</option>`).join("")}</datalist>`
                    + field("east", say("Easting"), round(h.easting, 1), "number", `step="any"`) + field("north", say("Northing"), round(h.northing, 1), "number", `step="any"`)
                    + slider("azimuth", say("Azimuth (grid)"), round(h.azimuth_deg, 1), 0, 360, 1, "°")
                    + slider("dip", say("Dip"), round(h.dip_deg, 1), -90, -1, 1, "°")
                    + slider("length", say("Length"), round(h.length_m, 1), 10, 1000, 5, "m")
                    + field("basis", say("Basis"), h.basis);
                html += `<div class="actions"><button type="button" class="button" id="sketch-move">${escapeHTML(say("Move the collar"))}</button><button type="button" class="button" id="sketch-aim">${escapeHTML(say("Aim at a point"))}</button></div>`;
                html += `<div id="sketch-preview"></div>`;
                html += `<p class="note">${escapeHTML(say("A preview, not a score: the drill calculation scores a hole once it is declared in its specification (designs.declared), as it scores its own designs on the region the hole names: a target volume, near miss, deposit-hypothesis body or best exploration ground. The crossings are read from the bodies this view draws. The view does not carry the calculation's terrain, so the collar's slope is left to the calculation, which holds it to the limit it gives; the rigs are those it declared."))}</p>`;
                html += `<p id="sketch-verdict"></p>`;
                const blocked = !holes.every(each => each.hole_id.trim() && each.region_id.trim()) || new Set(holes.map(each => each.hole_id.trim())).size !== holes.length;
                html += `<div class="actions"><button type="button" class="button" id="sketch-download"${blocked ? " disabled" : ""}>${escapeHTML(say("Download for the drill calculation"))}</button></div>`;
                if (blocked) html += `<p class="note">${escapeHTML(say("Each hole needs its id and drill region, and no two holes may share an id."))}</p>`;
            }
            panel.innerHTML = html;
            wire();
            options.changed();
        }
        function edit(change: (h: Hole) => void, again = false) {
            const h = hole();
            if (!h) return;
            change(h); message = "";
            if (again) render(); else { const prompted = panel.querySelector("#sketch-prompt"); if (prompted) prompted.textContent = prompt(); options.changed(); }
        }
        function wire() {
            const on = (id: string, event: string, act: (element: HTMLInputElement) => void) => {
                const element = panel.querySelector<HTMLInputElement>(`#sketch-${id}`);
                element?.addEventListener(event, () => act(element));
            };
            on("new", "click", () => { mode = "collar"; message = ""; current = -1; render(); });
            on("remove", "click", () => { holes.splice(current, 1); current = holes.length - 1; mode = holes.length ? null : "collar"; message = ""; render(); });
            on("hole", "change", element => { current = +element.value; mode = null; message = ""; render(); });
            on("move", "click", () => { mode = "move"; message = ""; render(); });
            on("aim", "click", () => { mode = "aim"; message = ""; render(); });
            on("download", "click", download);
            // The id and the region are checked as they are typed, but the panel is drawn again
            // only once they are left, so typing keeps its place.
            for (const [id, key] of [["id", "hole_id"], ["region", "region_id"], ["basis", "basis"]] as const) {
                on(id, "input", element => edit(h => { h[key] = element.value; }));
                on(id, "change", () => render());
            }
            for (const [id, key] of [["east", "easting"], ["north", "northing"]] as const)
                on(id, "change", element => { const value = parseFloat(element.value); if (Number.isFinite(value)) edit(h => { h[key] = value; }, true); });
            for (const [id, key, low, high] of [["azimuth", "azimuth_deg", 0, 360], ["dip", "dip_deg", -90, -0.01], ["length", "length_m", 0.1, Infinity]] as const) {
                const range = panel.querySelector<HTMLInputElement>(`#sketch-${id}`), number = panel.querySelector<HTMLInputElement>(`#sketch-${id}-value`);
                const take = (value: number) => {
                    if (!Number.isFinite(value)) return;
                    const kept = key === "azimuth_deg" ? ((value % 360) + 360) % 360 : Math.min(high, Math.max(low, value));
                    if (range && document.activeElement !== range) range.value = String(kept);
                    if (number && document.activeElement !== number) number.value = String(round(kept, 2));
                    edit(h => { h[key] = kept; });
                };
                range?.addEventListener("input", () => take(parseFloat(range.value)));
                number?.addEventListener("input", () => take(parseFloat(number.value)));
            }
        }
        function download() {
            const text = JSON.stringify(declared(holes), null, 2) + "\n";
            const stem = String(S.project || "view").replace(/[^A-Za-z0-9]+/g, "_");
            const link = document.createElement("a");
            link.download = `${stem}_Sketched_Holes_EPSG${S.epsg}_${today()}.json`;
            link.href = URL.createObjectURL(new Blob([text], {type: "application/json"}));
            link.click();
            setTimeout(() => URL.revokeObjectURL(link.href), 60000);
        }

        // A click on the view places the collar or aims the hole while the panel asks for one;
        // otherwise it does what it does without the sketch. A click the sketch takes goes no
        // further, so it opens no details (SceneInspection reads its clicks on the document).
        function place(x: number, y: number) {
            // The collar stands where the ground is clicked; where the ground is not drawn (its
            // opacity at 0), on the view's ground under whatever is clicked.
            const at = options.pick(x, y, key => key === "ground") ?? options.pick(x, y);
            if (!at) { message = say("Click the ground to place the collar."); render(); return; }
            const east = at.point[0] + O[0], north = at.point[1] + O[1], before = hole();
            if (mode === "move" && before) { before.easting = east; before.northing = north; mode = null; }
            else {
                // A new hole is set as the last one was, so a fan of holes is sketched by placing
                // their collars.
                const last = holes.at(-1), like = last ?? NEW_HOLE;
                holes.push({hole_id: nextId(), easting: east, northing: north, azimuth_deg: like.azimuth_deg, dip_deg: like.dip_deg, length_m: like.length_m,
                    region_id: last?.region_id ?? (regions.length === 1 ? regions[0].region : ""), basis: basis()});
                current = holes.length - 1; mode = "aim";
            }
            message = ""; render();
        }
        function aim(x: number, y: number) {
            const h = hole(), collar = h && collarOf(h), at = options.pick(x, y);
            if (!h || !collar || !at) { message = say("Nothing drawn under the cursor."); render(); return; }
            const r = SceneTools.measure(collar, [at.point[0] + O[0], at.point[1] + O[1], at.point[2] + O[2]]);
            if (!(r.plunge > 0.5)) { message = say("Aim at a point below the collar."); render(); return; }
            if (r.azimuth !== null) h.azimuth_deg = round(r.azimuth, 1);
            h.dip_deg = round(-Math.min(90, r.plunge), 1); h.length_m = Math.ceil(r.slope / 5) * 5;
            mode = null; message = ""; render();
        }
        canvas.addEventListener("pointerdown", event => { press = [event.clientX, event.clientY]; });
        canvas.addEventListener("click", event => {
            if (!open || !mode || !press || Math.hypot(event.clientX - press[0], event.clientY - press[1]) > 4) return;
            event.stopPropagation();
            if (mode === "aim") aim(event.clientX, event.clientY); else place(event.clientX, event.clientY);
        });
        window.addEventListener("keydown", event => {
            if (event.key !== "Escape" || !open || !mode || !holes.length) return;
            mode = null; message = ""; if (current < 0) current = holes.length - 1; render();
        });
        function toggle(on = !open) {
            open = on && offered;
            if (open) { if (!holes.length) mode = "collar"; options.opened(); }
            else mode = null;
            message = ""; render();
        }
        button.addEventListener("click", () => toggle());
        SceneI18n.onChange(() => { if (open) render(); });
        return {
            drawings, labels, close: () => { if (open) toggle(false); },
            /** The holes as the download writes them. */
            declared: () => declared(holes),
        };
    }
    return {HOLE_KEYS, DASH_M, direction, stretches, support, covered, covers, licence, rigsFor, declared, install};
})();
