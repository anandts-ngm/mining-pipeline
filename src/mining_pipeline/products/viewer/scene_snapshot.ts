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
   records 300 dots an inch (its pHYs chunk), so it prints at the paper size the menu names. */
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
    function overlay(ctx: CanvasRenderingContext2D, out: Size, state: SceneSnapshotState, drawn: ReturnType<typeof marks>) {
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
        const rgb = (c: number[], shade = 1) => `rgb(${Math.round(c[0] * shade)},${Math.round(c[1] * shade)},${Math.round(c[2] * shade)})`;
        let row = band + 20 * u;
        ctx.textAlign = "left";
        for (const item of state.rows) {
            ctx.fillStyle = rgb(item.colour); ctx.fillRect(12 * u, row - 9 * u, 10 * u, 10 * u);
            if (item.stripes) {
                ctx.save(); ctx.beginPath(); ctx.rect(12 * u, row - 9 * u, 10 * u, 10 * u); ctx.clip(); ctx.strokeStyle = rgb(item.colour, 0.55); ctx.lineWidth = u;
                for (let k = -8; k < 12; k += 4) { ctx.beginPath(); ctx.moveTo((12 + k) * u, row + u); ctx.lineTo((22 + k) * u, row - 9 * u); ctx.stroke(); }
                ctx.restore();
            }
            ctx.fillStyle = text; ctx.fillText(item.label, 28 * u, row); row += 16 * u;
        }
        // The parts beyond the depth of investigation drawn, in one row: the first one's colour,
        // dotted.
        if (state.dotted) {
            ctx.fillStyle = rgb(state.dotted.colour); ctx.fillRect(12 * u, row - 9 * u, 10 * u, 10 * u); ctx.fillStyle = rgb(state.dotted.colour, 0.55);
            for (const [dx, dy] of [[2.5, 2.5], [7.5, 2.5], [2.5, 7.5], [7.5, 7.5]]) { ctx.beginPath(); ctx.arc((12 + dx) * u, row + (dy - 9) * u, 1.3 * u, 0, 2 * Math.PI); ctx.fill(); }
            ctx.fillStyle = text; ctx.fillText(state.dotted.label, 28 * u, row);
        }
    }

    // ------------------------------------------------------------------------------- taking one
    type Options = {
        canvas: HTMLCanvasElement;
        /** The engine drawing the view, null before it is made. */
        engine: () => SceneEngineApi | null;
        /** Draws the view as the page shows it, labels and all. */
        draw: () => void;
        /** What the band, the north arrow, the scale bar and the legend say now. */
        state: () => SceneSnapshotState;
        /** The file's name without its scale and extension. */
        name: () => string;
        toast: (message: string, icon: string) => void;
    };
    /** The view at ``scale`` times the screen's size, as a PNG with its title band, and its size. */
    async function picture(o: Options, scale: number) {
        o.draw();
        const engine = o.engine();
        if (!engine) return null;
        const W = o.canvas.width, H = o.canvas.height, host = o.canvas.getBoundingClientRect(), out = size(W, H, host.width, scale);
        const state = o.state(), drawn = marks(host);
        const strip = document.createElement("canvas");
        strip.width = out.width; strip.height = out.band + H;
        const ctx = strip.getContext("2d", {willReadFrequently: true})!;
        const stream = new CompressionStream("deflate"), writer = stream.writable.getWriter(), data = new Response(stream.readable).arrayBuffer();
        for (let row = 0; row < scale; row++) {
            // The first strip holds the band above the first row of tiles.
            const top = row ? out.band + row * H : 0, height = row ? H : out.band + H;
            ctx.setTransform(1, 0, 0, 1, 0, -top);
            engine.tileRow(row, scale, column => ctx.drawImage(o.canvas, column * W, out.band + row * H));
            overlay(ctx, out, state, drawn);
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

    return {SCALES, PRINT_DPI, size, offered, paper, install};
})();
