// scene_panels.js is generated from scene_panels.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The action bar and the one panel it opens. The bar is a narrow strip of icon buttons along the
   page's left edge (Calcite's layout, drawn in Blueprint's dark theme), each naming one panel:
   the layers, the legend, the overview map, the details of a feature and the ranked anomaly
   bodies (where the scene holds any, ``offer``). A press opens its panel
   beside the strip and closes the one open before, so one panel at a time takes the scene; a
   press on the open panel's button, the panel's close button, Esc within the strip or the panel,
   or the page's H closes it, leaving the scene clear, and H opens the panel last open again.

   The strip is a toolbar for the keyboard: one stop of the Tab key, the arrow keys, Home and End
   moving along its buttons, Enter or Space pressing one. Each button says whether its panel is
   open (aria-expanded, with aria-controls naming the panel) and is named by its tooltip, which
   the panel's title repeats. A panel closed with the keyboard's focus inside it hands the focus
   to its button, so the reader is never left on a control the page has hidden. */
const ScenePanels = (() => {
    type Options = {
        /** The strip of buttons, each ``button[data-panel]`` with ``aria-controls`` naming its panel. */
        bar: HTMLElement;
        /** The frame the panels are shown in, beside the strip, and its title and close button. */
        dock: HTMLElement; title: HTMLElement; close: HTMLElement;
        /** Told when another panel opens, or none: the one open now and the one open before. */
        onChange: (open: string | null, previous: string | null) => void;
    };
    // The keys that move along the strip, by how far: the next, the previous, the first, the last.
    const MOVES: Record<string, number> = {ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1, Home: -Infinity, End: Infinity};
    function install(options: Options) {
        const {bar, dock, title, close, onChange} = options;
        const buttons = () => Array.from(bar.querySelectorAll<HTMLButtonElement>("button[data-panel]"));
        const offered = () => buttons().filter(button => !button.hidden);
        const buttonOf = (name: string | null) => buttons().find(button => button.dataset.panel === name) ?? null;
        const panelOf = (button: HTMLButtonElement) => document.getElementById(button.getAttribute("aria-controls") || "");
        let open: string | null = null, last: string | null = null;
        // One button of the strip takes the Tab key's stop: the open panel's, else the one last
        // reached, else the first.
        function tabStop(button: HTMLButtonElement | null) {
            const list = offered(), chosen = button && list.includes(button) ? button : list[0];
            for (const each of buttons()) each.tabIndex = each === chosen ? 0 : -1;
        }
        function relabel() {
            const own = buttonOf(open);
            title.textContent = own ? SceneToolbar.tip(own) : "";
        }
        /** Opens the panel ``name``, closing the one open, or closes it (``null``). */
        function show(name: string | null) {
            const next = buttonOf(name);
            if (name !== null && (!next || next.hidden)) return;
            const previous = open, active = document.activeElement;
            open = name;
            if (name !== null) last = name;
            for (const button of buttons()) {
                const shown = button.dataset.panel === name, panel = panelOf(button);
                button.setAttribute("aria-expanded", String(shown));
                if (panel) panel.hidden = !shown;
            }
            dock.hidden = name === null;
            relabel();
            const owner = next ?? buttonOf(previous);
            tabStop(owner);
            if (active instanceof HTMLElement && dock.contains(active) && (dock.hidden || active.closest("[hidden]"))) owner?.focus();
            if (previous !== name) onChange(name, previous);
        }
        /** Closes the open panel, or opens again the one last open (the first where none was). */
        function toggle() {
            if (open !== null) show(null);
            else show(last !== null && !buttonOf(last)?.hidden ? last : offered()[0]?.dataset.panel ?? null);
        }
        /** Offers the panel ``name`` or takes it away, closing it where it is open. */
        function offer(name: string, available: boolean) {
            const button = buttonOf(name);
            if (!button) return;
            button.hidden = !available;
            if (!available && open === name) show(null);
            tabStop(buttonOf(open));
        }
        bar.addEventListener("click", event => {
            const button = (event.target as Element).closest<HTMLButtonElement>("button[data-panel]");
            if (!button) return;
            show(open === button.dataset.panel ? null : button.dataset.panel ?? null);
            tabStop(button);
        });
        close.addEventListener("click", () => show(null));
        bar.addEventListener("keydown", event => {
            const step = MOVES[event.key];
            if (step === undefined) return;
            const list = offered(), at = list.indexOf(document.activeElement as HTMLButtonElement);
            if (!list.length) return;
            const to = Number.isFinite(step) ? (Math.max(at, 0) + step + list.length) % list.length : step < 0 ? 0 : list.length - 1;
            tabStop(list[to]!); list[to]!.focus();
            event.preventDefault();
        });
        // Esc closes the panel from the strip or from inside it, but not from a list, where it
        // closes the list's choices.
        for (const host of [bar, dock]) host.addEventListener("keydown", event => {
            if (event.key !== "Escape" || open === null || (event.target as Element).closest?.("select")) return;
            show(null);
        });
        tabStop(null);
        return {show, toggle, offer, relabel, get open() { return open; }};
    }
    return {install};
})();
