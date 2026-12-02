// scene_link.js is generated from scene_link.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* A link to the view as it is: the page's address records, after its #, where the camera stands,
   the vertical exaggeration, the language, the panel open and which layers are shown, so a copy
   of the address opens another reader's page on the same view, from the web site or from disk.

   The record follows the view as it changes, at most once in UPDATE_MS, and replaces the
   address rather than adding to the browser's history, so Back leaves the page rather than
   stepping through every turn of the camera. A layer is named by a short hash of what it is (a
   shell's model, quantity and level, a layer group's area and name), not by its place in the
   page, and only where it differs from how the page opens: a page built later, with layers added
   or taken away, shows the layers it holds as the link records them and ignores the rest.

   The fields, each optional but the version: v (the record's version), c (the point the camera
   turns about, easting, northing and RL in metres, then its yaw and tilt in radians, its
   distance and its lens shift), x (the vertical exaggeration), l (the language), p (the panel
   open, or none), g (the ground image shown, or none), o (the ground opacity), on and off (the
   layers shown that open hidden, and hidden that open shown). */
const SceneLink = (() => {
    const VERSION = "1";
    /** How long the view rests before the address follows it. */
    const UPDATE_MS = 400;
    const PANELS = new Set(["layers", "legend", "map", "details", "none"]);
    const TAG = /^[0-9a-z]{1,8}$/;
    /** A layer's short name in a link: the 32-bit FNV-1a hash of what it is, in base 36. */
    function tag(text) {
        let hash = 0x811c9dc5;
        for (const character of text) {
            hash ^= character.codePointAt(0);
            hash = Math.imul(hash, 0x01000193) >>> 0;
        }
        return hash.toString(36);
    }
    const fixed = (value, digits) => String(Number(value.toFixed(digits)));
    function encode(state) {
        const parts = [`v=${VERSION}`], p = state.pose;
        if (p)
            parts.push(`c=${[fixed(p.pivot[0], 1), fixed(p.pivot[1], 1), fixed(p.pivot[2], 1), fixed(p.yaw, 4), fixed(p.pitch, 4), String(Number(p.distance.toPrecision(6))), fixed(p.shift[0], 4), fixed(p.shift[1], 4)].join(",")}`);
        if (state.vexag !== undefined)
            parts.push(`x=${fixed(state.vexag, 2)}`);
        if (state.language)
            parts.push(`l=${state.language}`);
        if (state.panel !== undefined)
            parts.push(`p=${state.panel ?? "none"}`);
        if (state.drape !== undefined)
            parts.push(`g=${state.drape}`);
        if (state.opacity !== undefined)
            parts.push(`o=${fixed(state.opacity, 2)}`);
        if (state.on.length)
            parts.push(`on=${state.on.join(",")}`);
        if (state.off.length)
            parts.push(`off=${state.off.join(",")}`);
        return "#" + parts.join("&");
    }
    /** The view a page address records, or null where it records none this page can read; a
        field out of its range is left out, so the page keeps its own for it. */
    function decode(hash) {
        const fields = new Map();
        for (const part of hash.replace(/^#/, "").split("&")) {
            const at = part.indexOf("=");
            if (at <= 0)
                continue;
            try {
                fields.set(part.slice(0, at), decodeURIComponent(part.slice(at + 1)));
            }
            catch { /* a malformed field is no field */ }
        }
        if (fields.get("v") !== VERSION)
            return null;
        const numbers = (text) => text === undefined ? null : text.split(",").map(Number);
        const tags = (text) => (text || "").split(",").filter(item => TAG.test(item));
        const state = { on: tags(fields.get("on")), off: tags(fields.get("off")) };
        const c = numbers(fields.get("c"));
        if (c && c.length === 8 && c.every(Number.isFinite) && c[5] > 0)
            state.pose = { pivot: c.slice(0, 3), yaw: c[3], pitch: c[4], distance: c[5], shift: [c[6], c[7]] };
        const x = Number(fields.get("x"));
        if (fields.has("x") && Number.isFinite(x) && x >= 1 && x <= 4)
            state.vexag = x;
        const language = fields.get("l");
        if (language === "en" || language === "mn")
            state.language = language;
        const panel = fields.get("p");
        if (panel !== undefined && PANELS.has(panel))
            state.panel = panel === "none" ? null : panel;
        const drape = fields.get("g");
        if (drape !== undefined && (drape === "none" || TAG.test(drape)))
            state.drape = drape;
        const opacity = Number(fields.get("o"));
        if (fields.has("o") && Number.isFinite(opacity) && opacity >= 0 && opacity <= 1)
            state.opacity = opacity;
        return state;
    }
    /** The address of the page with ``hash`` in place of its own. */
    function address(hash) { return window.location.href.split("#")[0] + hash; }
    function install(options) {
        let timer = 0, noting = 0;
        function update() {
            clearTimeout(timer);
            timer = 0;
            const hash = encode(options.read());
            if (hash === window.location.hash)
                return;
            try {
                history.replaceState(history.state, "", address(hash));
            }
            catch { /* a page the browser lets no script readdress keeps its address */ }
        }
        /** The view changed: the address follows once it has rested UPDATE_MS. */
        function changed() { clearTimeout(timer); timer = setTimeout(update, UPDATE_MS); }
        // An address typed or pasted over the page's own shows its view at once.
        window.addEventListener("hashchange", () => { const state = decode(window.location.hash); if (state)
            options.apply(state); });
        async function copy(text) {
            try {
                await navigator.clipboard.writeText(text);
                return true;
            }
            catch { /* the clipboard may be closed to the page; the selection is tried instead */ }
            const area = document.createElement("textarea");
            area.value = text;
            area.setAttribute("readonly", "");
            area.style.position = "fixed";
            area.style.opacity = "0";
            document.body.append(area);
            area.select();
            let done = false;
            try {
                done = document.execCommand("copy");
            }
            catch {
                done = false;
            }
            area.remove();
            return done;
        }
        function note(text) {
            const box = options.note, button = options.button;
            if (!box || !button)
                return;
            box.textContent = text;
            box.hidden = false;
            const own = button.getBoundingClientRect();
            box.style.left = `${Math.round(Math.max(8, Math.min(own.right - box.offsetWidth, window.innerWidth - box.offsetWidth - 8)))}px`;
            box.style.top = `${Math.round(own.bottom + 6)}px`;
            clearTimeout(noting);
            noting = setTimeout(() => { box.hidden = true; }, 2000);
        }
        options.button?.addEventListener("click", () => {
            update();
            const link = window.location.href;
            copy(link).then(copied => note(options.say(copied ? "Link copied" : "The link could not be copied: copy the page's address instead")));
        });
        return { changed, update, read: () => decode(window.location.hash) };
    }
    return { install, encode, decode, tag };
})();
