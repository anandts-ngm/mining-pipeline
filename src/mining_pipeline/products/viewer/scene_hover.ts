// scene_hover.js is generated from scene_hover.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The pointer over the view: what it rests on.

   Once the pointer, no button held, has rested for REST_MS on a feature (a hole, a trench, a
   deposit body, a shell, a line) a small card by the pointer names it, its kind and one or two
   of its key values, as its details give them. The card goes as soon as the pointer moves off, a button or key is pressed, the wheel turns, or
   a panel lies over the point; it never takes the pointer, so a click goes through it to the
   view. The keyboard reaches the same and more through a feature's details, which the layer
   tree opens. */
const SceneHover = (() => {
    /** How long the pointer rests before a card. */
    const REST_MS = 400;
    /** How far the pointer may drift, in pixels, and still be resting on what the card names. */
    const DRIFT_PX = 6;
    /** The card's gap from the pointer and the margin it keeps from the window's edges. */
    const GAP = 14, MARGIN = 8;
    type Card = {title: string; kind: string; rows: [string, string][]};
    type Options = {
        canvas: HTMLCanvasElement;
        card: HTMLElement;
        /** What the pointer rests on at (x, y), as a card, or null for nothing. */
        describe: (x: number, y: number) => Card | null;
        /** Whether the page's own surface at (x, y) is the view (no panel or menu over it). */
        open: (x: number, y: number) => boolean;
        /** Called whenever the card is taken away (the page lets go of what it drew heavier). */
        hidden?: () => void;
    };
    function install(options: Options) {
        const {canvas, card} = options;
        let resting = 0, shownAt: [number, number] | null = null;
        function hide() { card.hidden = true; card.replaceChildren(); shownAt = null; options.hidden?.(); }
        function show(content: Card, x: number, y: number) {
            const title = document.createElement("b"), kind = document.createElement("small");
            title.textContent = content.title; kind.textContent = content.kind;
            card.replaceChildren(title, kind);
            if (content.rows.length) {
                const list = document.createElement("dl");
                for (const [label, value] of content.rows) { const term = document.createElement("dt"), detail = document.createElement("dd"); term.textContent = label; detail.textContent = value; list.append(term, detail); }
                card.append(list);
            }
            card.hidden = false;
            const width = card.offsetWidth, height = card.offsetHeight;
            const left = x + GAP + width + MARGIN > window.innerWidth ? x - GAP - width : x + GAP;
            const top = y + GAP + height + MARGIN > window.innerHeight ? y - GAP - height : y + GAP;
            card.style.left = `${Math.round(Math.max(MARGIN, left))}px`; card.style.top = `${Math.round(Math.max(MARGIN, top))}px`;
            shownAt = [x, y];
        }
        function rest(x: number, y: number) {
            resting = 0;
            if (!options.open(x, y)) { hide(); return; }
            const content = options.describe(x, y);
            if (content) show(content, x, y); else hide();
        }
        canvas.addEventListener("pointermove", event => {
            if (event.buttons || event.pointerType === "touch") { hide(); clearTimeout(resting); return; }
            const x = event.clientX, y = event.clientY;
            if (shownAt && Math.hypot(x - shownAt[0], y - shownAt[1]) > DRIFT_PX) hide();
            clearTimeout(resting); resting = setTimeout(() => rest(x, y), REST_MS);
        });
        const away = () => { clearTimeout(resting); hide(); };
        canvas.addEventListener("pointerleave", away);
        for (const name of ["pointerdown", "wheel", "keydown"]) window.addEventListener(name, away, {capture: true});
        return {hide};
    }
    return {install, REST_MS};
})();
