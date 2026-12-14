// scene_snapshot.js is generated from scene_snapshot.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The view saved as a PNG picture with its title band, labels, north arrow, scale bar and the
   shells shown: at the screen's own size, or at 2, 4 or 8 times it for a print (the owner's
   request of 8 December 2026: an A3 to A1 sheet at about 300 dots an inch).

   A picture larger than the screen is drawn in tiles, each the canvas's own size and the frame's
   camera narrowed to its part (SceneThree's tileRow), one row of tiles at a time into a strip as
   wide as the picture, and each strip is compressed into the file before the next is drawn
   (CompressionStream's deflate, the zlib stream a PNG's image data is). Neither the graphics card
   nor the page holds more than the screen's frame and one strip: 8 times a 1920 by 1080 canvas
   is a 15360 by 8640 picture, drawn as 64 tiles in 8 strips of 66 MB each, where the whole
   picture would take 530 MB at once. The labels, title band, north arrow, scale bar and legend
   are drawn over each strip at the picture's scale (``unit``, the picture's pixels for each of
   the screen's CSS pixels), so each keeps its size against the view. A print scale's file
   records 300 dots an inch (its pHYs chunk), so it prints at the paper size the menu names.

   The legend is the legend panel's, read from its entries as the page wrote them
   (scene_legend), so the picture groups what the panel groups and counts what it counts: one
   entry for the deposit bodies, one for each fixed scale's shells. Its titles, swatch rows,
   colour bars and value ranges are drawn; its notes, details, tables and switches are left to
   the page. It flows down columns from the band's corner over at most half the picture's
   width, and what finds no room is counted on its last line, so a long legend does not run
   past the picture's foot. */
const SceneSnapshot = (() => {
    const say = SceneI18n.t, format = SceneI18n.format;
    /** The scales offered: the screen's own and three for print. */
    const SCALES = [1, 2, 4, 8];
    /** The dots an inch a print scale's picture records and the menu's paper sizes are named at. */
    const PRINT_DPI = 300;
    /** The title band's height, in CSS pixels. */
    const BAND = 54;
    /** The widest canvas Chrome draws on (its limit on either side), which a strip as wide as the
        picture must keep within; a scale beyond it is not offered. */
    const MOST_SIDE = 32767;
    /** The ISO 216 A sizes, the long and the short side in millimetres, largest first; their
        names are the standard's in every language. */
    const PAPERS: Record<string, [number, number]> = {A0: [1189, 841], A1: [841, 594], A2: [594, 420], A3: [420, 297], A4: [297, 210]};

    type Size = {width: number; height: number; unit: number; band: number};
    /** The picture at ``scale`` of a canvas ``width`` by ``height`` device pixels and ``cssWidth``
        CSS pixels across: its pixels, the band's, and its pixels for each CSS pixel. */
    function size(width: number, height: number, cssWidth: number, scale: number): Size {
        const unit = scale * width / Math.max(1, cssWidth), band = Math.round(BAND * unit);
        return {width: scale * width, height: band + scale * height, unit, band};
    }
    /** The scales a canvas ``width`` device pixels across can be saved at. */
    function offered(width: number) { return SCALES.filter(scale => scale * width <= MOST_SIDE); }
    /** The largest A size a picture fills at ``dpi`` or finer, fitted within the sheet either way
        round; null below A4. */
    function paper(width: number, height: number, dpi = PRINT_DPI) {
        const long = Math.max(width, height), short = Math.min(width, height);
        return Object.entries(PAPERS).find(([, [a, b]]) => Math.max(long / (a / 25.4), short / (b / 25.4)) >= dpi)?.[0] ?? null;
    }

    // ------------------------------------------------------------------------------ the PNG file
    const CRC_TABLE = (() => {
        const table = new Uint32Array(256);
        for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; table[n] = c >>> 0; }
        return table;
    })();
    function crc(parts: Uint8Array[]) {
        let c = 0xffffffff;
        for (const part of parts) for (let i = 0; i < part.length; i++) c = CRC_TABLE[(c ^ part[i]) & 255] ^ (c >>> 8);
        return (c ^ 0xffffffff) >>> 0;
    }
    function chunk(type: string, data: Uint8Array): Uint8Array[] {
        const name = new TextEncoder().encode(type), head = new Uint8Array(8), tail = new Uint8Array(4);
        new DataView(head.buffer).setUint32(0, data.length); head.set(name, 4);
        new DataView(tail.buffer).setUint32(0, crc([name, data]));
        return [head, data, tail];
    }
    function words(...values: number[]) { const out = new Uint8Array(4 * values.length), view = new DataView(out.buffer); values.forEach((v, i) => view.setUint32(4 * i, v)); return out; }
    /** A PNG of ``width`` by ``height`` pixels, 8-bit red, green and blue, from its compressed
        image data, recording ``dpi`` where given. */
    function png(width: number, height: number, data: Uint8Array, dpi: number | null) {
        const header = new Uint8Array(13);
        header.set(words(width, height)); header.set([8, 2, 0, 0, 0], 8);
        const perMetre = dpi ? Math.round(dpi / 0.0254) : 0, physical = new Uint8Array(9);
        physical.set(words(perMetre, perMetre)); physical[8] = 1;
        const parts = [new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]), ...chunk("IHDR", header), ...(dpi ? chunk("pHYs", physical) : []), ...chunk("IDAT", data), ...chunk("IEND", new Uint8Array(0))];
        return new Blob(parts as BlobPart[], {type: "image/png"});
    }
    /** A strip's rows as a PNG's image data holds them: each opens with its filter, Sub (each
        byte less its left neighbour's), and gives each pixel's red, green and blue, the picture
        being opaque. */
    function rows(pixels: Uint8ClampedArray, width: number, height: number) {
        const line = 1 + 3 * width, out = new Uint8Array(line * height);
        for (let y = 0; y < height; y++) {
            const o = y * line, p = y * width * 4;
            out[o] = 1;
            let r = 0, g = 0, b = 0;
            for (let x = 0; x < width; x++) {
                const i = p + 4 * x, j = o + 1 + 3 * x, R = pixels[i], G = pixels[i + 1], B = pixels[i + 2];
                out[j] = R - r; out[j + 1] = G - g; out[j + 2] = B - b;
                r = R; g = G; b = B;
            }
        }
        return out;
    }

    // ----------------------------------------------------------------------- what is drawn over it
    type Leader = {circle: boolean; points: number[]; colour: string; width: number; opacity: number; fill: string};
    type Label = {text: string; x: number; y: number; dot: number; font: [string, number, string]; colour: string; opacity: number; swatch: string};
    /** The labels and the lines leading moved names back, as the page has them on the screen, in
        CSS pixels from the canvas's corner. */
    function marks(host: DOMRect) {
        const layer = document.getElementById("labels")!.getBoundingClientRect(), dx = layer.left - host.left, dy = layer.top - host.top;
        const leaders: Leader[] = [...document.querySelectorAll<SVGElement>("#labels svg.leaders path,#labels svg.leaders circle")].map(el => {
            const style = getComputedStyle(el), at = (name: string) => +(el.getAttribute(name) ?? 0), circle = el.tagName === "circle";
            const points = circle ? [at("cx") + dx, at("cy") + dy, at("r")] : (el.getAttribute("d")!.match(/-?[\d.]+/g) || []).slice(0, 4).map(Number).map((v, k) => v + (k % 2 ? dy : dx));
            return {circle, points, colour: style.stroke, width: parseFloat(style.strokeWidth) || 1, opacity: parseFloat(style.strokeOpacity) || 1, fill: style.fill};
        });
        const labels: Label[] = [...document.querySelectorAll<HTMLElement>("#labels div")].map(el => {
            const r = el.getBoundingClientRect(), style = getComputedStyle(el), swatch = el.classList.contains("deposit") ? style.getPropertyValue("--swatch").trim() : "", inset = swatch ? 12 : 0;
            return {text: el.textContent!, x: r.left + inset + (r.width - inset) / 2 - host.left, y: r.top + r.height / 2 - host.top, dot: r.left + 4 - host.left,
                font: [style.fontWeight, parseFloat(style.fontSize), style.fontFamily], colour: style.color, opacity: parseFloat(style.opacity) || 1, swatch};
        });
        return {leaders, labels};
    }
    const token = (name: string, fallback: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
    /** Everything drawn over the view, ``out``'s scale: the title band in the toolbar's colours
        (Blueprint's dark gray 1 under its rule, the title in the text's light gray and the facts
        beneath it in the secondary text's gray), the leaders and labels, the north arrow, the
        scale bar and the shells shown. */
    function overlay(ctx: CanvasRenderingContext2D, out: Size, state: SceneSnapshotState, drawn: ReturnType<typeof marks>, laid: Laid) {
        const u = out.unit, band = out.band, text = token("--text", "#f6f7f9"), facts = token("--text-2", "#c5cbd3");
        const family = getComputedStyle(document.body).fontFamily, font = (px: number, weight = "") => `${weight ? weight + " " : ""}${px * u}px ${family}`;
        ctx.fillStyle = token("--bp-dark-gray-1", "#1c2127"); ctx.fillRect(0, 0, out.width, band);
        ctx.fillStyle = token("--edge", "rgba(255,255,255,.2)"); ctx.fillRect(0, band - u, out.width, u);
        const x = (v: number) => v * u, y = (v: number) => band + v * u;
        // The lines leading moved names back to their bodies, under the labels, each stroke as the
        // page draws it.
        for (const leader of drawn.leaders) {
            ctx.save(); ctx.strokeStyle = leader.colour; ctx.lineWidth = leader.width * u; ctx.globalAlpha = leader.opacity; ctx.beginPath();
            const p = leader.points;
            if (leader.circle) { ctx.arc(x(p[0]), y(p[1]), p[2] * u, 0, 2 * Math.PI); ctx.fillStyle = leader.fill; ctx.fill(); }
            else { ctx.moveTo(x(p[0]), y(p[1])); ctx.lineTo(x(p[2]), y(p[3])); }
            ctx.stroke(); ctx.restore();
        }
        // Each label as the page writes it: its font and colour over a dark halo, at its opacity,
        // a deposit body's swatch before it.
        for (const label of drawn.labels) {
            ctx.save(); ctx.globalAlpha = label.opacity; ctx.font = `${label.font[0]} ${label.font[1] * u}px ${label.font[2]}`; ctx.textAlign = "center"; ctx.textBaseline = "middle";
            if (label.swatch) { ctx.fillStyle = label.swatch; ctx.beginPath(); ctx.arc(x(label.dot), y(label.y), 3.5 * u, 0, 2 * Math.PI); ctx.fill(); }
            ctx.lineJoin = "round"; ctx.lineWidth = 3 * u; ctx.strokeStyle = "rgba(9,12,16,0.85)"; ctx.strokeText(label.text, x(label.x), y(label.y));
            ctx.fillStyle = label.colour; ctx.fillText(label.text, x(label.x), y(label.y)); ctx.restore();
        }
        ctx.textAlign = "left"; ctx.textBaseline = "alphabetic"; ctx.fillStyle = text; ctx.font = font(16, "600"); ctx.fillText(state.title, 12 * u, 22 * u);
        ctx.font = font(12); ctx.fillStyle = facts; ctx.fillText(state.facts, 12 * u, 42 * u); ctx.fillStyle = text;
        const cx = out.width - 40 * u, cy = band + 40 * u;
        ctx.save(); ctx.translate(cx, cy); ctx.rotate(state.compass); ctx.scale(u, u);
        ctx.beginPath(); ctx.moveTo(0, -17); ctx.lineTo(6, 4); ctx.lineTo(0, 0); ctx.lineTo(-6, 4); ctx.closePath(); ctx.fill(); ctx.restore();
        ctx.textAlign = "center"; ctx.fillText(state.north, cx, cy + 30 * u);
        if (state.scale) {
            const x0 = out.width - 20 * u - state.scale.px * u, y0 = out.height - 24 * u;
            ctx.fillRect(x0, y0, state.scale.px * u, 4 * u); ctx.textAlign = "right"; ctx.fillText(state.scale.label, out.width - 20 * u, y0 - 6 * u);
        }
        drawLegend(ctx, laid, u, band, family);
    }

    // -------------------------------------------------------------------------------- the legend
    /** A swatch as the legend panel draws it: its colour, the darker one of its stripes, its
        opacity (a faint swatch's, as faint as what it keys is drawn), and how it is drawn
        (striped, a dot as on a body's label, glowing, a line in the line's colour, solid, dashed,
        ticked or stepped and on a chip of light ground where the line is dark, or an icon). */
    type LineKind = "solid" | "dashed" | "ticked" | "stepped";
    type Swatch = {colour: string; dark: string; opacity: number; stripes: boolean; round: boolean; glow: string;
        line: {colour: string; kind: LineKind; chip: string} | null; icon: string};
    const LINE_KINDS: LineKind[] = ["solid", "dashed", "ticked", "stepped"];
    type Tick = {at: number; text: string; marked: boolean};
    type Line =
        | {kind: "title" | "group" | "words"; text: string}
        | {kind: "row"; text: string; swatch: Swatch; faint: boolean}
        | {kind: "ramp"; colours: string[]; levels: Tick[]; decades: Tick[]};
    type Placed = {line: Line; x: number; y: number; texts: string[]};
    type Column = {x: number; y: number; width: number; height: number};
    /** The legend laid out in CSS pixels from the view's corner below the band: its lines where
        they are drawn, the columns' panels, and how many rows found no room. */
    type Laid = {placed: Placed[]; columns: Column[]; left: number};

    const COLOUR = /rgba?\([^)]*\)|#[0-9a-f]{3,8}\b/gi;
    const coloursOf = (css: string) => css.match(COLOUR) || [];
    const clear = (colour: string) => /^rgba\([^)]*,\s*0\)$/.test(colour);
    const textOf = (el: Element) => (el.textContent || "").replace(/\s+/g, " ").trim();
    function swatch(el: HTMLElement): Swatch {
        const style = getComputedStyle(el), image = style.backgroundImage, painted = coloursOf(image).filter(c => !clear(c));
        const base = clear(style.backgroundColor) ? "" : style.backgroundColor, stripes = image.includes("repeating-linear-gradient");
        // A striped swatch's first colour is its own, then its stripes'.
        const dark = stripes ? painted[painted.length - 1] : "";
        const colour = stripes ? painted[0] : base || painted[0] || "rgb(128,128,128)";
        const kind = LINE_KINDS.find(name => el.classList.contains(name));
        return {colour, dark: dark || colour, opacity: parseFloat(style.opacity) || 1, stripes, round: el.classList.contains("dot"),
            glow: el.classList.contains("glow") ? style.getPropertyValue("--glow").trim() : "",
            line: el.classList.contains("line") && kind ? {colour: style.getPropertyValue("--dash").trim(), kind, chip: el.classList.contains("chip") ? base : ""} : null,
            icon: el.dataset.icon || ""};
    }
    function scaleBar(el: HTMLElement): Line {
        const at = (span: HTMLElement) => (parseFloat(span.style.left) || 0) / 100;
        const ramp = el.querySelector<HTMLElement>(".ramp");
        return {kind: "ramp", colours: ramp ? coloursOf(getComputedStyle(ramp).backgroundImage) : [],
            levels: [...el.querySelectorAll<HTMLElement>(".scale-levels>.level")].map(level => ({at: at(level), text: textOf(level), marked: level.classList.contains("marked")})),
            decades: [...el.querySelectorAll<HTMLElement>(".scale-decades>span")].map(span => ({at: at(span), text: textOf(span), marked: false}))};
    }
    /** A swatch row's words, the place a shell's row names in small type after them. */
    function rowText(el: HTMLElement) {
        const own = [...el.childNodes].filter(node => !(node instanceof HTMLElement && node.matches(".sw,small"))).map(node => node.textContent || "").join("").replace(/\s+/g, " ").trim();
        return [own, ...[...el.querySelectorAll(":scope>small")].map(textOf)].filter(Boolean).join(" · ");
    }
    /** What the page leaves out of a printed legend: an entry hidden from the legend, the notes
        (in small type or set aside), details, tables and switches. */
    const LEFT_OUT = ".legend-item.off,[hidden],details,table,label,button,pre,svg,small,.row,.note,.grpnote,.aside";
    /** The lines of the legend panel's entries in ``host``, in its order. */
    function legendLines(host: HTMLElement): Line[] {
        let out: Line[] = [];
        const visit = (el: HTMLElement) => {
            if (el.matches(LEFT_OUT)) return;
            const first = el.firstElementChild, words = textOf(el);
            if (el.matches(".entry>b")) { if (words) out.push({kind: "title", text: words}); }
            else if (el.matches(".grp")) out.push({kind: "group", text: words});
            else if (el.matches(".scale-bar")) { out.push(scaleBar(el)); el.querySelectorAll<HTMLElement>(":scope>.range").forEach(visit); }
            else if (el.matches(".ramp")) out.push({kind: "ramp", colours: coloursOf(getComputedStyle(el).backgroundImage), levels: [], decades: []});
            else if (first?.matches(".sw")) { const row = rowText(el); if (row) out.push({kind: "row", text: row, swatch: swatch(first as HTMLElement), faint: !!el.closest(".ghost")}); }
            else if (!el.children.length || el.matches(".range")) { if (words) out.push({kind: "words", text: words}); }
            else for (const child of el.children) visit(child as HTMLElement);
        };
        // An entry whose lines are all notes keeps no title of its own.
        const lines: Line[] = [];
        for (const child of host.children) {
            out = [];
            visit(child as HTMLElement);
            lines.push(...out.filter((line, k) => line.kind !== "title" || (k + 1 < out.length && out[k + 1].kind !== "title")));
        }
        return lines;
    }

    /** A column's width, its panel's padding, the margin from the view's edges and between the
        columns, and the swatch's size and the room before a row's words, in CSS pixels. */
    const COLUMN = 250, PAD = 8, MARGIN = 12, SWATCH = 10, INDENT = 16;
    /** Each kind of line's font weight and size, the height of its first line of words and of
        each further one, the most lines of words it is wrapped to, and the gap above it. */
    const KINDS = {
        title: {weight: "600", size: 12, first: 17, leading: 15, most: 2, gap: 7},
        group: {weight: "600", size: 10.5, first: 15, leading: 13, most: 2, gap: 3},
        row: {weight: "", size: 12, first: 15, leading: 14, most: 3, gap: 0},
        words: {weight: "", size: 11, first: 14, leading: 13, most: 3, gap: 0},
    } as const;
    const RAMP = 10, TICK_ROW = 13, TICK_SIZE = 10;
    const font = (weight: string, size: number, family: string) => `${weight ? weight + " " : ""}${size}px ${family}`;
    function lineHeight(line: Line, texts: string[]) {
        if (line.kind === "ramp") return (line.levels.some(t => t.text) ? TICK_ROW : 4) + RAMP + (line.decades.length ? TICK_ROW : 0) + 2;
        const kind = KINDS[line.kind];
        return kind.first + (Math.max(1, texts.length) - 1) * kind.leading;
    }
    /** ``text`` cut with an ellipsis to ``room`` CSS pixels in the measure's font. */
    function fit(measure: CanvasRenderingContext2D, text: string, room: number) {
        if (measure.measureText(text).width <= room) return text;
        let low = 0, high = text.length;
        while (low < high) { const mid = (low + high + 1) >> 1; if (measure.measureText(text.slice(0, mid).trimEnd() + "…").width <= room) low = mid; else high = mid - 1; }
        return text.slice(0, low).trimEnd() + "…";
    }
    /** ``text`` wrapped at its spaces to ``room`` CSS pixels in the measure's font, in at most
        ``most`` lines, the last cut with an ellipsis where it holds more. */
    function wrap(measure: CanvasRenderingContext2D, text: string, room: number, most: number) {
        const lines: string[] = [];
        let rest = text.split(" ");
        while (rest.length && lines.length < most - 1) {
            let n = 1;
            while (n < rest.length && measure.measureText(rest.slice(0, n + 1).join(" ")).width <= room) n++;
            lines.push(fit(measure, rest.slice(0, n).join(" "), room));
            rest = rest.slice(n);
        }
        if (rest.length) lines.push(fit(measure, rest.join(" "), room));
        return lines;
    }
    /** ``lines`` laid down columns from the corner of a view ``width`` by ``height`` CSS pixels,
        over at most half its width, their words wrapped within a column: a title or group
        heading is not left at a column's foot without its first line, and where the lines find
        no room the last says how many rows were left out, so no column runs past the view's
        foot. */
    function layout(lines: Line[], width: number, height: number, family: string): Laid {
        const measure = document.createElement("canvas").getContext("2d")!;
        const room = COLUMN - 2 * PAD, texts = (line: Line) => {
            if (line.kind === "ramp") return [];
            const kind = KINDS[line.kind];
            measure.font = font(kind.weight, kind.size, family);
            return wrap(measure, line.text, room - (line.kind === "row" ? INDENT : 0), kind.most);
        };
        const words = lines.map(texts), heights = lines.map((line, k) => lineHeight(line, words[k]));
        const most = Math.max(1, Math.floor((width / 2 - MARGIN) / (COLUMN + MARGIN))), bottom = height - MARGIN - PAD;
        const placed: Placed[] = [], columns: Column[] = [], more = KINDS.words.first;
        let y = 0, k = 0;
        const open = () => { columns.push({x: MARGIN + columns.length * (COLUMN + MARGIN), y: MARGIN, width: COLUMN, height: 0}); y = MARGIN + PAD; };
        open();
        for (; k < lines.length; k++) {
            const line = lines[k], top = y === MARGIN + PAD, gap = top || line.kind === "ramp" ? 0 : KINDS[line.kind].gap, h = heights[k];
            const heading = line.kind === "title" || line.kind === "group", next = heading && k + 1 < lines.length ? heights[k + 1] : 0;
            const last = columns.length === most, reserve = last && k + 1 < lines.length ? more : 0;
            if (y + gap + h + next + reserve > bottom) {
                if (!last && !top) { open(); k--; continue; }
                if (y + gap + h + reserve > bottom || heading) break;
            }
            const column = columns[columns.length - 1];
            placed.push({line, x: column.x + PAD, y: y + gap, texts: words[k]});
            y += gap + h; column.height = y + PAD - MARGIN;
        }
        const left = k < lines.length ? lines.slice(k).filter(line => line.kind === "row").length || lines.length - k : 0;
        if (left && y + more <= bottom + PAD) {
            const column = columns[columns.length - 1], line: Line = {kind: "words", text: format("… and {0} more", left)};
            placed.push({line, x: column.x + PAD, y, texts: texts(line)}); y += more; column.height = y + PAD - MARGIN;
        }
        return {placed, columns: columns.filter(column => column.height > 0), left};
    }
    /** The legend laid out for a view ``width`` by ``height`` CSS pixels from the legend panel's
        entries in ``host``. */
    function legend(host: HTMLElement | null, width: number, height: number): Laid {
        const lines = host ? legendLines(host) : [];
        return lines.length ? layout(lines, width, height, getComputedStyle(document.body).fontFamily) : {placed: [], columns: [], left: 0};
    }
    function drawSwatch(ctx: CanvasRenderingContext2D, s: Swatch, x: number, y: number, size: number) {
        ctx.save(); ctx.globalAlpha *= s.opacity;
        if (s.line) {
            // Each piece of the line a bar: x, y, width and height as shares of the swatch.
            const bar = (a: number, b: number, w: number, h: number) => ctx.fillRect(x + a * size, y + b * size, w * size, h * size), t = 0.14;
            if (s.line.chip) { ctx.fillStyle = s.line.chip; ctx.fillRect(x, y, size, size); }
            ctx.fillStyle = s.line.colour;
            if (s.line.kind === "dashed") for (const k of [0, 0.6]) bar(k, 0.5 - t / 2, 0.4, t);
            else if (s.line.kind === "stepped") { bar(0, 0.25, 0.56, t); bar(0.44, 0.25, t, 0.5); bar(0.44, 0.75 - t, 0.56, t); }
            else {
                bar(0, 0.5 - t / 2, 1, t);
                if (s.line.kind === "ticked") for (const k of [0.17, 0.5, 0.83]) bar(k - t / 2, 0.2, t, 0.6);
            }
            ctx.restore(); return;
        }
        if (s.icon) {
            ctx.translate(x, y); ctx.scale(size / 16, size / 16); ctx.fillStyle = s.colour;
            ctx.fill(new Path2D(SceneIcons.path(s.icon)), "evenodd");
            ctx.restore(); return;
        }
        if (s.glow) { ctx.shadowColor = s.glow; ctx.shadowBlur = 0.6 * size; }
        ctx.fillStyle = s.colour; ctx.beginPath();
        if (s.round) ctx.arc(x + size / 2, y + size / 2, size / 2, 0, 2 * Math.PI); else ctx.rect(x, y, size, size);
        ctx.fill(); ctx.shadowBlur = 0; ctx.clip();
        if (s.stripes) {
            ctx.strokeStyle = s.dark; ctx.lineWidth = 0.2 * size;
            for (let k = -size; k < 2 * size; k += 0.5 * size) { ctx.beginPath(); ctx.moveTo(x + k, y + size); ctx.lineTo(x + k + size, y); ctx.stroke(); }
        }
        ctx.restore();
    }
    /** The legend laid out in ``laid`` over its columns' panels, at the picture's scale ``u`` below
        a band ``band`` pixels tall: the titles in the text's colour, the group headings in the
        muted one, the rows with their swatches, and the colour bars with their levels and
        decades as the panel marks them. */
    function drawLegend(ctx: CanvasRenderingContext2D, laid: Laid, u: number, band: number, family: string) {
        const text = token("--text", "#f6f7f9"), facts = token("--text-2", "#c5cbd3"), muted = token("--muted", "#abb3bf");
        const X = (v: number) => v * u, Y = (v: number) => band + v * u;
        ctx.save();
        ctx.fillStyle = token("--bp-dark-gray-1", "#1c2127"); ctx.globalAlpha = 0.94;
        for (const column of laid.columns) ctx.fillRect(X(column.x), Y(column.y), column.width * u, column.height * u);
        ctx.globalAlpha = 1; ctx.textAlign = "left"; ctx.textBaseline = "middle";
        for (const {line, x, y, texts} of laid.placed) {
            if (line.kind === "ramp") {
                const top = y + (line.levels.some(t => t.text) ? TICK_ROW : 4), room = COLUMN - 2 * PAD;
                if (line.colours.length) {
                    const gradient = ctx.createLinearGradient(X(x), 0, X(x + room), 0);
                    line.colours.forEach((colour, k) => gradient.addColorStop(line.colours.length > 1 ? k / (line.colours.length - 1) : 0, colour));
                    ctx.fillStyle = gradient; ctx.fillRect(X(x), Y(top), room * u, RAMP * u);
                }
                const tick = (t: Tick, from: number, to: number, label: number) => {
                    ctx.fillStyle = t.marked ? text : facts; ctx.fillRect(X(x + t.at * room - 0.5), Y(from), u, (to - from) * u);
                    if (!t.text) return;
                    ctx.font = font("", TICK_SIZE * u, family); ctx.textAlign = t.at < 0.06 ? "left" : t.at > 0.94 ? "right" : "center";
                    ctx.fillText(t.text, X(x + t.at * room), Y(label)); ctx.textAlign = "left";
                };
                for (const t of line.levels) tick(t, top - 4, top, top - 9);
                for (const t of line.decades) tick(t, top + RAMP, top + RAMP + 3, top + RAMP + 9);
                continue;
            }
            // The swatch beside a row's first line of words, its further lines under the first.
            const kind = KINDS[line.kind], middle = y + kind.first / 2, indent = line.kind === "row" ? INDENT : 0;
            ctx.save();
            if (line.kind === "row") { if (line.faint) ctx.globalAlpha = 0.45; drawSwatch(ctx, line.swatch, X(x), Y(middle) - SWATCH * u / 2, SWATCH * u); }
            ctx.font = font(kind.weight, kind.size * u, family); ctx.fillStyle = line.kind === "title" || line.kind === "row" ? text : line.kind === "group" ? muted : facts;
            texts.forEach((words, n) => ctx.fillText(words, X(x + indent), Y(middle + n * kind.leading)));
            ctx.restore();
        }
        ctx.restore();
    }

    // ------------------------------------------------------------------------------- taking one
    type Options = {
        canvas: HTMLCanvasElement;
        /** The engine drawing the view, null before it is made. */
        engine: () => SceneEngineApi | null;
        /** Draws the view as the page shows it, labels and all. */
        draw: () => void;
        /** What the band, the north arrow and the scale bar say now. */
        state: () => SceneSnapshotState;
        /** The legend panel's entries brought up to date (scene_legend), which the picture's
            legend is read from. */
        legend: () => HTMLElement | null;
        /** The file's name without its scale and extension. */
        name: () => string;
        toast: (message: string, icon: string) => void;
    };
    /** The view at ``scale`` times the screen's size, as a PNG with its title band, and its size. */
    async function picture(o: Options, scale: number) {
        // Drawn at the screen's own pixels, which the canvas takes only while the camera rests.
        o.engine()?.rest();
        o.draw();
        const engine = o.engine();
        if (!engine) return null;
        const W = o.canvas.width, H = o.canvas.height, host = o.canvas.getBoundingClientRect(), out = size(W, H, host.width, scale);
        const state = o.state(), drawn = marks(host), laid = legend(o.legend(), host.width, host.height);
        const strip = document.createElement("canvas");
        strip.width = out.width; strip.height = out.band + H;
        const ctx = strip.getContext("2d", {willReadFrequently: true})!;
        const stream = new CompressionStream("deflate"), writer = stream.writable.getWriter(), data = new Response(stream.readable).arrayBuffer();
        for (let row = 0; row < scale; row++) {
            // The first strip holds the band above the first row of tiles.
            const top = row ? out.band + row * H : 0, height = row ? H : out.band + H;
            ctx.setTransform(1, 0, 0, 1, 0, -top);
            engine.tileRow(row, scale, column => ctx.drawImage(o.canvas, column * W, out.band + row * H));
            overlay(ctx, out, state, drawn, laid);
            await writer.write(rows(ctx.getImageData(0, 0, out.width, height).data, out.width, height));
        }
        await writer.close();
        return {blob: png(out.width, out.height, new Uint8Array(await data), scale > 1 ? PRINT_DPI : null), width: out.width, height: out.height};
    }
    /** Saves the view at ``scale`` as a PNG file, saying so. */
    async function take(o: Options, scale: number) {
        if (scale > 1) o.toast(format("Drawing the snapshot at {0}×", scale), "camera");
        const taken = await picture(o, scale);
        o.draw();
        if (!taken) return;
        const link = document.createElement("a"), href = URL.createObjectURL(taken.blob);
        link.download = `${o.name()}${scale > 1 ? `_${scale}x` : ""}.png`; link.href = href; link.click();
        // The address is let go once the download has surely read it.
        setTimeout(() => URL.revokeObjectURL(href), 60000);
        o.toast(say("Snapshot saved"), "camera");
    }

    /** The Snapshot button, saving the view at the screen's size, and the arrow beside it opening
        the menu of the larger sizes, each with its pixels and the paper it prints at 300 dots an
        inch or finer. */
    function install(o: Options & {button: HTMLElement; more: HTMLElement; menu: HTMLElement}) {
        let busy = false;
        const run = (scale: number) => {
            if (busy) return;
            busy = true; o.button.setAttribute("aria-busy", "true");
            take(o, scale).catch(error => o.toast(format("The snapshot could not be saved: {0}", String(error)), "info-sign"))
                .finally(() => { busy = false; o.button.removeAttribute("aria-busy"); });
        };
        const items = () => Array.from(o.menu.querySelectorAll<HTMLButtonElement>("button"));
        function open(shown: boolean, focus = false) {
            o.menu.hidden = !shown;
            o.more.setAttribute("aria-expanded", String(shown));
            if (!shown) return;
            const W = o.canvas.width, H = o.canvas.height, css = o.canvas.getBoundingClientRect().width;
            o.menu.replaceChildren(...offered(W).map(scale => {
                const item = document.createElement("button"), made = size(W, H, css, scale), sheet = scale > 1 ? paper(made.width, made.height) : null;
                item.type = "button"; item.setAttribute("role", "menuitem"); item.dataset.scale = String(scale);
                item.textContent = format("{0}× · {1} × {2} px", scale, made.width, made.height) + (sheet ? " · " + format("{0} at {1} dpi", sheet, PRINT_DPI) : "");
                item.addEventListener("click", () => { open(false); run(scale); });
                return item;
            }));
            const box = o.more.getBoundingClientRect();
            o.menu.style.left = `${Math.max(0, Math.min(box.left, window.innerWidth - o.menu.offsetWidth - 8))}px`;
            if (focus) items()[0]?.focus();
        }
        o.button.addEventListener("click", () => run(1));
        o.more.addEventListener("click", event => { event.stopPropagation(); open(!!o.menu.hidden); });
        o.more.addEventListener("keydown", event => {
            if (event.key === "ArrowDown") open(true, true);
            else if (event.key === "Escape" && !o.menu.hidden) open(false);
            else return;
            event.preventDefault(); event.stopPropagation();
        });
        o.menu.addEventListener("keydown", event => {
            const list = items(), at = list.indexOf(document.activeElement as HTMLButtonElement);
            if (event.key === "Escape") { open(false); o.more.focus(); }
            else if (event.key === "ArrowDown") list[(at + 1) % list.length]?.focus();
            else if (event.key === "ArrowUp") list[(at + list.length - 1) % list.length]?.focus();
            else return;
            event.preventDefault(); event.stopPropagation();
        });
        document.addEventListener("pointerdown", event => { if (!o.menu.hidden && !o.menu.contains(event.target as Node) && !o.more.contains(event.target as Node)) open(false); });
        return {take: (scale: number) => take(o, scale), picture: (scale: number) => picture(o, scale)};
    }

    return {SCALES, PRINT_DPI, size, offered, paper, legend, install};
})();
