// scene_search.js is generated from scene_search.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The toolbar's search box: type part of an id or a name (a hole, a trench, a deposit body or the
   inventory body it was drawn from, an IP line, an area, any named feature of an outline layer)
   and the features that match are listed beneath it as the reader types, the closest first; a
   choice takes the view to the feature and opens its details where it has them.

   The box is a combobox over a listbox, as WAI-ARIA's pattern has it: the arrow keys move
   through the matches (the box keeps the keyboard's focus and names the one marked by
   aria-activedescendant), Enter takes the one marked (the first where none is), Escape closes
   the list and, pressed again, empties the box. Ids stay as recorded; the kinds of feature are
   in the page's language. */
const SceneSearch = (() => {
    const say = (text) => typeof SceneI18n !== "undefined" ? SceneI18n.t(text) : text;
    /** The most matches the list shows. */
    const SHOWN = 12;
    // Matching ignores case and accents, so "zhdh" finds ZHDH2601.
    const fold = (text) => text.normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase().trim();
    /** How well ``item`` matches ``query`` (already folded): 0 none, higher closer. An id or name
        equal to the query ranks first, then one starting with it, one with a word starting with
        it, and one holding it anywhere; the item's other words rank below its own name. */
    function score(item, query) {
        if (!query)
            return 0;
        let best = 0;
        [item.name, ...(item.also || [])].forEach((text, k) => {
            const own = fold(text), weight = k === 0 ? 1 : 0.5;
            const found = own === query ? 4 : own.startsWith(query) ? 3 : own.split(/[\s·,()/:_-]+/).some(word => word.startsWith(query)) ? 2 : own.includes(query) ? 1 : 0;
            best = Math.max(best, found * weight);
        });
        return best;
    }
    /** The items matching ``query``, the closest first, then in the order given. */
    function matches(items, query, limit = SHOWN) {
        const folded = fold(query);
        return items.map((item, order) => ({ item, order, score: score(item, folded) })).filter(entry => entry.score > 0)
            .sort((a, b) => b.score - a.score || a.order - b.order).slice(0, limit).map(entry => entry.item);
    }
    function install(options) {
        const { input, list, items, choose } = options;
        let shown = [], active = -1;
        function place() {
            const box = input.getBoundingClientRect();
            list.style.left = `${Math.round(Math.max(8, Math.min(box.left, window.innerWidth - list.offsetWidth - 8)))}px`;
            list.style.top = `${Math.round(box.bottom + 4)}px`;
        }
        function mark(index) {
            active = index;
            list.querySelectorAll("[role=option]").forEach((option, k) => option.setAttribute("aria-selected", String(k === active)));
            const option = active >= 0 ? list.querySelector(`#search-option-${active}`) : null;
            if (option) {
                input.setAttribute("aria-activedescendant", option.id);
                option.scrollIntoView({ block: "nearest" });
            }
            else
                input.removeAttribute("aria-activedescendant");
        }
        function close() {
            list.hidden = true;
            list.replaceChildren();
            shown = [];
            active = -1;
            input.setAttribute("aria-expanded", "false");
            input.removeAttribute("aria-activedescendant");
        }
        function open() {
            const query = input.value;
            if (!fold(query)) {
                close();
                return;
            }
            shown = matches(items(), query);
            list.replaceChildren();
            if (!shown.length) {
                const none = document.createElement("li");
                none.className = "none";
                none.setAttribute("role", "presentation");
                none.textContent = say("No feature matches");
                list.append(none);
            }
            shown.forEach((item, k) => {
                const option = document.createElement("li"), name = document.createElement("span"), kind = document.createElement("small");
                option.id = `search-option-${k}`;
                option.setAttribute("role", "option");
                option.setAttribute("aria-selected", "false");
                name.className = "name";
                name.textContent = item.name;
                kind.textContent = [say(item.kind), item.area ? say(item.area) : "", item.note ?? ""].filter(Boolean).join(" · ");
                option.append(name, kind);
                // A press keeps the keyboard's focus in the box, and the click takes the match.
                option.addEventListener("pointerdown", event => event.preventDefault());
                option.addEventListener("click", () => take(k));
                list.append(option);
            });
            list.hidden = false;
            input.setAttribute("aria-expanded", "true");
            place();
            mark(-1);
        }
        function take(index) {
            const item = shown[index];
            if (!item)
                return;
            input.value = item.name;
            close();
            choose(item);
        }
        input.addEventListener("input", open);
        input.addEventListener("focus", () => { if (input.value)
            open(); });
        input.addEventListener("blur", () => close());
        input.addEventListener("keydown", event => {
            if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                if (list.hidden)
                    open();
                if (shown.length)
                    mark(event.key === "ArrowDown" ? (active + 1) % shown.length : (active - 1 + shown.length) % shown.length);
                event.preventDefault();
            }
            else if (event.key === "Enter") {
                if (list.hidden)
                    open();
                take(active >= 0 ? active : 0);
                event.preventDefault();
            }
            else if (event.key === "Escape") {
                // Escape closes the list, then empties the box; it goes no further, so it does not
                // also close the details or the panel open.
                if (!list.hidden)
                    close();
                else
                    input.value = "";
                event.preventDefault();
                event.stopPropagation();
            }
        });
        window.addEventListener("resize", () => { if (!list.hidden)
            place(); });
        /** The box's name and hint in the page's language. */
        function relabel() {
            input.placeholder = say(input.dataset.placeholder || "");
            if (!list.hidden)
                open();
        }
        relabel();
        return { relabel, close, matches: (query) => matches(items(), query) };
    }
    return { install, matches, fold };
})();
