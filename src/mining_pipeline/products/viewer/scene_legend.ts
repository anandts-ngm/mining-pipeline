// scene_legend.js is generated from scene_legend.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The legend's entries as switches of the layers they explain. A press on an entry (or Enter or
   Space on it) hides its layers, through the layer tree's own ticks as a click there would, so
   the tree and the view follow; the entry stays in the legend, dimmed and marked as off, and a
   press on it shows again the layers it hid. "Show the hidden entries" shows them all again. An
   entry whose layers the reader shows again from the tree is an ordinary entry once more; one
   whose layers the tree hides is left out of the legend, as before, since the legend lists what
   is shown.

   The page builds the entries (scene_page.updateLegend), each with the selectors of the ticks
   that show its layers in the tree, or its own way to hide and show them (the ground image's).
   While an entry is hidden it keeps the ticks it turned off (``remembered``), which the page
   reads to go on drawing the entry for them. */
const SceneLegend = (() => {
    type Toggle = {off: () => void; on: () => void};
    type Entry = {key: string; order: number; html: string; ticks?: string[]; own?: Toggle};
    type Options = {
        /** The element the entries are written into, and the one holding "Show the hidden entries". */
        host: HTMLElement; actions: HTMLElement;
        /** The tree's tick a selector names. */
        tick: (selector: string) => HTMLInputElement | null;
        /** Runs ``change`` switching several ticks, the view drawn once after it. */
        batch: (change: () => void) => void;
        /** Builds the legend again. */
        refresh: () => void;
        say: (text: string) => string; format: (template: string, ...values: unknown[]) => string;
    };
    function install(options: Options) {
        const {host, actions} = options;
        const hidden = new Map<string, {ticks: string[]; own?: Toggle}>(), shown = new Map<string, Entry>();
        const switchable = (entry: Entry) => !!entry.own || !!entry.ticks?.length;
        // While an entry switches its ticks one after another, the legend built after each must
        // not take the ticks still on for a reader's choice in the tree.
        let switching = false;
        function batch(change: () => void) { switching = true; try { options.batch(change); } finally { switching = false; } }
        function set(selectors: string[], on: boolean) {
            for (const selector of selectors) { const tick = options.tick(selector); if (tick && tick.checked !== on) { tick.checked = on; tick.dispatchEvent(new Event("change")); } }
        }
        /** The ticks an entry hidden from the legend turned off, or null for an entry not hidden. */
        function remembered(key: string) { return hidden.get(key)?.ticks ?? null; }
        /** Forgets the entries whose layers the reader has shown again from the tree. */
        function prune() {
            if (switching) return;
            for (const [key, held] of hidden) if (held.ticks.some(selector => options.tick(selector)?.checked)) hidden.delete(key);
        }
        function toggle(key: string) {
            const held = hidden.get(key), entry = shown.get(key);
            if (held) { hidden.delete(key); batch(() => { if (held.own) held.own.on(); else set(held.ticks, true); }); }
            else if (entry && switchable(entry)) {
                const on = (entry.ticks || []).filter(selector => options.tick(selector)?.checked);
                hidden.set(key, entry.own ? {ticks: [], own: entry.own} : {ticks: on});
                batch(() => { if (entry.own) entry.own.off(); else set(on, false); });
            }
            options.refresh();
            host.querySelector<HTMLElement>(`[data-legend="${CSS.escape(key)}"]`)?.focus();
        }
        function showAll() {
            const all = [...hidden.values()];
            hidden.clear();
            batch(() => { for (const held of all) { if (held.own) held.own.on(); else set(held.ticks, true); } });
            options.refresh();
        }
        /** Writes ``entries`` (in the tree's order by ``order``) after ``prefix``; an entry of a key
            hidden from the legend is drawn off. */
        function render(prefix: string, entries: Entry[]) {
            shown.clear();
            for (const entry of entries) shown.set(entry.key, entry);
            const off = (key: string) => hidden.has(key);
            host.innerHTML = prefix + entries.slice().sort((a, b) => a.order - b.order).map(entry => {
                if (!switchable(entry) && !off(entry.key)) return entry.html;
                const pressed = !off(entry.key);
                return `<div class="legend-item${pressed ? "" : " off"}" data-legend="${entry.key.replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`)}" role="button" tabindex="0" aria-pressed="${pressed}">${entry.html}</div>`;
            }).join("");
            actions.hidden = !hidden.size;
            actions.replaceChildren();
            if (hidden.size) {
                const button = document.createElement("button");
                button.type = "button"; button.className = "button"; button.id = "legend-show-hidden";
                button.textContent = options.format("Show the hidden entries ({0})", hidden.size);
                button.addEventListener("click", showAll);
                actions.append(button);
            }
        }
        // A press inside an entry's own controls (a table's details, a link) is the control's.
        const own = (target: EventTarget | null) => target instanceof Element && !!target.closest("summary,a,button,select,input,textarea");
        host.addEventListener("click", event => {
            const item = (event.target as Element).closest?.<HTMLElement>("[data-legend]");
            if (!item || own(event.target)) return;
            toggle(item.dataset.legend!);
        });
        host.addEventListener("keydown", event => {
            const item = event.target as HTMLElement;
            if (!item.dataset?.legend || (event.key !== "Enter" && event.key !== " ")) return;
            event.preventDefault(); toggle(item.dataset.legend);
        });
        return {render, remembered, prune, toggle, showAll, forget: (key: string) => { hidden.delete(key); }, get hidden() { return [...hidden.keys()]; }};
    }
    return {install};
})();
