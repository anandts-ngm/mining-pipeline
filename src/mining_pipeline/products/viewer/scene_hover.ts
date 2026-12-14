// scene_hover.js is generated from scene_hover.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The pointer over the view: what lies under it.

   While the pointer moves over the view with no button held, what lies under it is read at most
   once an animation frame, and never while the camera moves (once it rests it is read again,
   where the pointer moved meanwhile): the page reads there the status bar's point and the
   features with details stacked along the ray, the one a click opens first and the rest nearest
   the eye first (SceneEngineApi.under). A small card follows the pointer, naming the feature
   highlighted, its kind, the glossary's one-line meaning of that kind where the glossary explains
   it (SceneGlossary.meaningIn), and one or two of its key values, as its details give them, and listing
   every feature under the pointer where there are more than one. The step key (STEP, and with
   Shift back) moves the highlight and the card through them, and a click on that point opens the
   one highlighted. The card goes as soon as nothing with details lies under the pointer, the
   pointer leaves the view, a button or another key is pressed, the wheel turns, or a panel lies
   over the point; it never takes the pointer, so a click goes through it to the view. The
   keyboard reaches the same and more through a feature's details, which the layer tree opens. */
const SceneHover = (() => {
    const format = SceneI18n.format;
    /** The card's gap from the pointer and the margin it keeps from the window's edges. */
    const GAP = 14, MARGIN = 8;
    /** How far a click may lie, in pixels, from where what lies under the pointer was read and
        still open the feature highlighted there: as far as a press may move and still click
        (SceneInspection). */
    const CLICK_PX = 4;
    /** The key that steps through what lies under the pointer, as the shortcuts dialog names it. */
    const STEP = "D";
    /** How long a read waits for the next animation frame before it is made without one: a
        browser that draws no frames for a while (headless Chrome under virtual time) still reads. */
    const FRAME_WAIT_MS = 50;
    type Card = {title: string; kind: string; rows: [string, string][]};
    /** A feature under the pointer, by its details' key, and its card, made when it is shown. */
    type Under = {key: string; card: () => Card};
    type Options = {
        canvas: HTMLCanvasElement;
        card: HTMLElement;
        /** What lies under (x, y): the features with details, the one a click opens first and the
            rest nearest the eye first; the page reads the status bar's point there too. */
        read: (x: number, y: number) => Under[];
        /** The pointer has left the view. */
        left: () => void;
        /** Whether the page's own surface at (x, y) is the view (no panel or menu over it). */
        open: (x: number, y: number) => boolean;
        /** Whether the camera moves, while nothing is read. */
        moving: () => boolean;
        /** The feature highlighted under the pointer, by its key; null when none is. */
        highlight: (key: string | null) => void;
    };
    // A key typed into a field is the field's.
    const typing = (target: EventTarget | null) => target instanceof HTMLElement && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));
    function install(options: Options) {
        const {canvas, card} = options;
        // ``at`` the pointer's last point over the view; ``stack`` what lay under it when last
        // read, at ``readAt``, ``index`` the one highlighted and ``stepped`` whether the reader
        // chose it with the step key, so it stays highlighted while it is still under the pointer.
        let at: [number, number] | null = null, queued = 0, late: ReturnType<typeof setTimeout> | undefined, waiting = false;
        let stack: Under[] = [], index = 0, stepped = false, readAt: [number, number] | null = null, cards = new Map<string, Card>();
        const cardOf = (item: Under) => { let made = cards.get(item.key); if (!made) { made = item.card(); cards.set(item.key, made); } return made; };
        function place(x: number, y: number) {
            const width = card.offsetWidth, height = card.offsetHeight;
            const left = x + GAP + width + MARGIN > window.innerWidth ? x - GAP - width : x + GAP;
            const top = y + GAP + height + MARGIN > window.innerHeight ? y - GAP - height : y + GAP;
            card.style.left = `${Math.round(Math.max(MARGIN, left))}px`; card.style.top = `${Math.round(Math.max(MARGIN, top))}px`;
        }
        function hide() {
            if (card.hidden) return;
            card.hidden = true; card.replaceChildren(); options.highlight(null);
        }
        function forget() { stack = []; index = 0; stepped = false; readAt = null; cards = new Map(); }
        function render() {
            const content = cardOf(stack[index]), title = document.createElement("b"), kind = document.createElement("small");
            title.textContent = content.title; kind.textContent = content.kind;
            card.replaceChildren(title, kind);
            // What the kind of feature means, in a line of the glossary (SceneGlossary), since the
            // card never takes the pointer and its words cannot be hovered.
            const meaning = SceneGlossary.meaningIn(content.kind);
            if (meaning) { const line = document.createElement("p"); line.className = "meaning"; line.textContent = meaning; card.append(line); }
            if (content.rows.length) {
                const list = document.createElement("dl");
                for (const [label, value] of content.rows) { const term = document.createElement("dt"), detail = document.createElement("dd"); term.textContent = label; detail.textContent = value; list.append(term, detail); }
                card.append(list);
            }
            if (stack.length > 1) {
                const list = document.createElement("ol"), hint = document.createElement("small");
                list.className = "under";
                stack.forEach((item, k) => {
                    const entry = document.createElement("li"), named = cardOf(item);
                    entry.textContent = `${named.title} · ${named.kind}`;
                    if (k === index) entry.setAttribute("aria-current", "true");
                    list.append(entry);
                });
                hint.className = "hint"; hint.textContent = format("Under the pointer, nearest first: {0} / {1}. {2}: next, Shift+{2}: back", index + 1, stack.length, STEP);
                card.append(list, hint);
            }
            card.hidden = false;
        }
        function read() {
            cancelAnimationFrame(queued); clearTimeout(late); queued = 0;
            if (!at) return;
            if (options.moving()) { waiting = true; hide(); return; }
            const [x, y] = at, found = options.read(x, y), kept = stepped ? found.findIndex(item => item.key === stack[index]?.key) : -1;
            stack = found; readAt = [x, y]; cards = new Map();
            index = Math.max(0, kept); stepped = kept > 0;
            if (!found.length || !options.open(x, y)) { hide(); return; }
            render(); place(x, y); options.highlight(stack[index].key);
        }
        const schedule = () => { if (queued) return; queued = requestAnimationFrame(read); late = setTimeout(read, FRAME_WAIT_MS); };
        canvas.addEventListener("pointermove", event => {
            if (event.buttons || event.pointerType === "touch") { at = null; hide(); return; }
            at = [event.clientX, event.clientY];
            if (!card.hidden) place(at[0], at[1]);
            schedule();
        });
        canvas.addEventListener("pointerleave", () => { at = null; cancelAnimationFrame(queued); clearTimeout(late); queued = 0; hide(); forget(); options.left(); });
        // A press hides the card but keeps what lay under the pointer, which its click opens.
        window.addEventListener("pointerdown", hide, {capture: true});
        window.addEventListener("wheel", () => { hide(); forget(); }, {capture: true});
        window.addEventListener("keydown", event => {
            if (event.key.toUpperCase() === STEP && !event.ctrlKey && !event.altKey && !event.metaKey && !typing(event.target) && !card.hidden && stack.length > 1) {
                event.preventDefault();
                index = (index + (event.shiftKey ? stack.length - 1 : 1)) % stack.length; stepped = index > 0;
                render(); if (at) place(at[0], at[1]); options.highlight(stack[index].key);
                return;
            }
            hide(); forget();
        }, {capture: true});
        return {
            hide,
            /** The camera has come to rest: what lies under the pointer is read again where it
                moved meanwhile. */
            again: () => { if (waiting) { waiting = false; schedule(); } },
            /** The feature a click at (x, y) opens where the reader stepped to one behind the
                nearest there; null opens the nearest. */
            chosen: (x: number, y: number) => readAt && index > 0 && Math.hypot(x - readAt[0], y - readAt[1]) <= CLICK_PX ? stack[index].key : null,
        };
    }
    return {install, STEP};
})();
