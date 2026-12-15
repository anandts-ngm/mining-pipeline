// scene_glossary.js is generated from scene_glossary.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The glossary: one plain explanation of each term the view shows, in English and Mongolian
   (products/glossary.json, read and checked by products/glossary.py). Every page carries it in
   its ``glossary-data`` element (glossary.payload), so this script holds none of its words, and the
   view's own sentences about the bands of evidence take the bands' bounds from it (``bands``).

   The terms a text uses are found by the glossary's one rule (Glossary.spans), ported here and
   held to the Python by a test over the whole dictionary: at each place the leftmost alias wins,
   and of those starting there the longest; an alias with no lower-case letter (an abbreviation:
   SR, DOI, ӨТ) matches only as written and any other in any case; every alias starts at the start
   of a word; an English alias and an abbreviation end at the end of one, while a Mongolian alias
   may run on into the suffixes Mongolian adds to a word. A word's characters are letters, digits
   and the underscore of every script ([\p{L}\p{N}_]), which is what Python's \w matches.

   A term in a panel's text (a feature's details, the legend, the guide) is underlined with dots
   and gives its one-line meaning (``what``) in the page's tooltip (``mark``); where the text is
   not itself a control, a click on the term opens the Glossary panel at its entry. A label names
   its deposit model and band by the body's data rather than by its words (``linked``). The
   Glossary panel, beside About, lists every term by group with what it is, why it matters, what
   it does not mean and more, and finds them by a search over their names, aliases and what they
   are. */
const SceneGlossary = (() => {
    const say = SceneI18n.t, format = SceneI18n.format, escapeHTML = SceneI18n.escapeHTML;
    const WORD = "[\\p{L}\\p{N}_]";
    /** The order the bands' bounds fill a sentence's slots in: a weak factor is below {0};
        positive evidence starts at {1}, strong at {2} and very strong at {3}. */
    const BOUNDS = ["weak_below", "positive_from", "strong_from", "very_strong_from"];
    /** What a click on a term must leave to the element it lies in: a control of its own. */
    const ACTING = "button, a, label, summary, input, select, textarea, [role=button], [data-inspect], [tabindex]";
    /** Where no term is marked: a control's own words, code, and text already marked or carrying
        a tooltip of its own. A legend's entry, a switch, is marked, but a click on its term stays
        the entry's. */
    const UNMARKED = "button, a, input, select, textarea, option, script, style, kbd, code, svg, scene-icon, .term, [data-tip], [data-no-terms]";
    type Span = {start: number; end: number; term: GlossaryTerm};
    let data: GlossaryPayload = {groups: [], terms: [], bounds: {}};
    let patterns: Record<string, [RegExp, GlossaryTerm][]> = {en: [], mn: []};

    function pattern(alias: string, language: string): RegExp {
        const abbreviation = !/\p{Lowercase}/u.test(alias), ends = abbreviation || language === "en";
        const body = alias.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&") + (ends ? `(?!${WORD})` : "");
        return new RegExp(`(?<!${WORD})${body}`, abbreviation ? "gu" : "giu");
    }
    /** The glossary ``payload`` carries: its terms' matching rule is built, and the deposit
        models' names in both languages, which the glossary takes from products/model_names.py,
        are given to the dictionary. */
    function configure(payload: GlossaryPayload | null | undefined) {
        data = payload ?? {groups: [], terms: [], bounds: {}};
        patterns = {en: [], mn: []};
        for (const language of ["en", "mn"] as const)
            patterns[language] = data.terms.flatMap(term => term.aliases[language].map((alias): [RegExp, GlossaryTerm] => [pattern(alias, language), term]));
        SceneI18n.learn(Object.fromEntries(data.terms.filter(term => term.refers.deposit_model).map(term => [term.term.en, term.term.mn])));
    }
    /** Where ``text`` uses a term in ``language``, in order and never overlapping (Glossary.spans). */
    function spans(text: string, language: string): Span[] {
        const found: Span[] = [];
        for (const [regex, term] of patterns[language] ?? [])
            for (const hit of text.matchAll(regex)) found.push({start: hit.index, end: hit.index + hit[0].length, term});
        found.sort((a, b) => a.start - b.start || (b.end - b.start) - (a.end - a.start));
        const chosen: Span[] = [];
        let reached = 0;
        for (const span of found) if (span.start >= reached) { chosen.push(span); reached = span.end; }
        return chosen;
    }
    const language = () => (SceneI18n.language === "mn" ? "mn" : "en");
    const words = (value: GlossaryWords | null | undefined) => (value ? value[language()] : "");
    /** The term the glossary gives for what the data names (a deposit model by its key, a band by
        its name), not for a word. */
    function byRef(kind: "deposit_model" | "evidence_band" | "magnetic_grid", key: string | null | undefined) {
        return key == null ? undefined : data.terms.find(term => term.refers[kind] === key);
    }
    /** The one-line meaning of the first term ``text`` uses, in the page's language, or "". */
    function meaningIn(text: string) { return words(spans(text, language())[0]?.term.what); }
    /** ``template``, one of the page's sentences about the bands of evidence, in the page's
        language with the bands' bounds in its slots (BOUNDS). */
    function bands(template: string) { return format(template, ...BOUNDS.map(name => data.bounds[name] ?? "")); }

    function marked(term: GlossaryTerm, text: string, clickable: boolean) {
        const span = document.createElement("span");
        span.className = "term"; span.dataset.term = term.id; span.dataset.tip = words(term.what); span.textContent = text;
        span.setAttribute("aria-description", span.dataset.tip);
        if (clickable) span.dataset.open = "";
        return span;
    }
    /** Underlines with dots, under ``root``, the first use of each term in its text, each giving
        its meaning in the tooltip; a click opens the Glossary panel at it where ``clickable`` and
        the term lies in no control. */
    function mark(root: Element, clickable = false) {
        const seen = new Set<string>(), nodes: Text[] = [];
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {acceptNode: node => (node.parentElement?.closest(UNMARKED) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT)});
        while (walker.nextNode()) nodes.push(walker.currentNode as Text);
        for (const node of nodes) {
            const text = node.data, hits = spans(text, language()).filter(span => !seen.has(span.term.id) && (seen.add(span.term.id), true));
            if (!hits.length) continue;
            const pieces: (string | Node)[] = [];
            let at = 0;
            for (const {start, end, term} of hits) { pieces.push(text.slice(at, start), marked(term, text.slice(start, end), clickable && !node.parentElement?.closest(ACTING))); at = end; }
            pieces.push(text.slice(at));
            node.replaceWith(...pieces.filter(piece => piece !== ""));
        }
    }
    /** ``text`` as HTML, each of ``links`` (a piece of the text and the term the data names it
        by) underlined where the text first holds it: a label, whose hover gives the meanings
        (``linkedTitle``). */
    function linked(text: string, links: [piece: string, term: GlossaryTerm | undefined][]) {
        const places = links.flatMap(([piece, term]) => {
            const start = term && piece ? text.indexOf(piece) : -1;
            return start < 0 || !term ? [] : [{start, end: start + piece.length, term}];
        }).sort((a, b) => a.start - b.start);
        let html = "", at = 0;
        for (const {start, end, term} of places) {
            if (start < at) continue;
            html += `${escapeHTML(text.slice(at, start))}<span class="term" data-term="${escapeHTML(term.id)}">${escapeHTML(text.slice(start, end))}</span>`;
            at = end;
        }
        return html + escapeHTML(text.slice(at));
    }
    /** The lines a label's hover adds for the terms its data names: each term's name and meaning. */
    function linkedTitle(terms: (GlossaryTerm | undefined)[]) {
        return terms.filter((term): term is GlossaryTerm => !!term).map(term => `${words(term.term)}: ${words(term.what)}`).join("\n");
    }

    let dialog: HTMLDialogElement | null = null, query = "";
    const drafts = () => data.terms.filter(term => term.review !== "reviewed").length;
    /** Whether the search ``needle`` is in the term's names or aliases, in either language, or in
        what it is: a term whose longer explanation only mentions the word is not a match. */
    function found(term: GlossaryTerm, needle: string) {
        if (!needle) return true;
        const haystack = [term.term.en, term.term.mn, ...term.aliases.en, ...term.aliases.mn, words(term.what)];
        return haystack.some(text => text.toLocaleLowerCase().includes(needle));
    }
    function entry(term: GlossaryTerm) {
        const own = language(), other = own === "mn" ? "en" : "mn", item = document.createElement("details"), summary = document.createElement("summary");
        item.className = "glossary-term"; item.id = `glossary-${term.id}`; item.dataset.term = term.id;
        const name = document.createElement("b"), alias = document.createElement("small"), what = document.createElement("span");
        name.textContent = term.term[own]; alias.textContent = term.term[other]; what.className = "glossary-what"; what.textContent = term.what[own];
        summary.append(name, " ", alias);
        if (term.review !== "reviewed" && drafts() < data.terms.length) { const tag = document.createElement("span"); tag.className = "tag"; tag.textContent = say("Draft"); summary.append(" ", tag); }
        summary.append(what);
        item.append(summary);
        const list = document.createElement("dl");
        const row = (label: string, text: string) => { if (!text) return; const dt = document.createElement("dt"), dd = document.createElement("dd"); dt.textContent = say(label); dd.textContent = text; list.append(dt, dd); };
        row("Why it matters", words(term.why)); row("What it does not mean", words(term.not)); row("More", words(term.more));
        row("Sources", term.published.join("; "));
        item.append(list);
        return item;
    }
    /** The panel's list in the page's language, the terms the search finds alone. */
    function fill() {
        if (!dialog) return;
        const needle = query.trim().toLocaleLowerCase(), list = dialog.querySelector<HTMLElement>("#glossary-list")!, none = dialog.querySelector<HTMLElement>("#glossary-none")!;
        const open = new Set([...list.querySelectorAll<HTMLDetailsElement>("details[open]")].map(item => item.dataset.term));
        list.replaceChildren();
        let shown = 0;
        for (const group of data.groups) {
            const terms = data.terms.filter(term => term.group === group.id && found(term, needle));
            if (!terms.length) continue;
            const heading = document.createElement("div"); heading.className = "grp"; heading.textContent = words(group.name);
            list.append(heading, ...terms.map(term => { const item = entry(term); item.open = open.has(term.id); return item; }));
            shown += terms.length;
        }
        none.hidden = shown > 0;
    }
    /** The Glossary panel in ``host``, opened by ``opener``. */
    function install(host: HTMLDialogElement, opener: HTMLElement) {
        dialog = host;
        build();
        opener.addEventListener("click", () => open());
        // A click on a term marked clickable (``mark``) opens its entry.
        document.addEventListener("click", event => {
            const term = (event.target as Element | null)?.closest?.<HTMLElement>(".term[data-open]");
            if (term?.dataset.term) open(term.dataset.term);
        });
        SceneI18n.onChange(build);
    }
    function build() {
        if (!dialog) return;
        dialog.innerHTML = `<h2 id="glossary-title">${escapeHTML(say("Glossary"))}</h2>`
            + (drafts() ? `<div class="callout" role="note" id="glossary-draft">${escapeHTML(say("Draft: these explanations await review by a company geologist."))}</div>` : "")
            + `<input type="search" id="glossary-search" autocomplete="off" spellcheck="false" placeholder="${escapeHTML(say("Search the glossary"))}" aria-label="${escapeHTML(say("Search the glossary"))}">`
            + `<div id="glossary-list"></div><div id="glossary-none" class="note" hidden>${escapeHTML(say("No term matches."))}</div>`
            + `<button type="button" id="glossary-close">${escapeHTML(say("Close"))}</button>`;
        const search = dialog.querySelector<HTMLInputElement>("#glossary-search")!;
        search.value = query;
        search.addEventListener("input", () => { query = search.value; fill(); });
        dialog.querySelector("#glossary-close")!.addEventListener("click", () => dialog!.close());
        fill();
    }
    /** Opens the Glossary panel, at the entry of the term ``id`` where one is given. */
    function open(id?: string) {
        if (!dialog) return;
        if (id) { query = ""; build(); }
        if (!dialog.open) { if (typeof dialog.showModal === "function") dialog.showModal(); else dialog.setAttribute("open", ""); }
        const item = id ? dialog.querySelector<HTMLDetailsElement>(`#glossary-${CSS.escape(id)}`) : null;
        if (item) { item.open = true; item.scrollIntoView({block: "nearest"}); item.querySelector("summary")?.focus(); }
    }

    if (typeof document !== "undefined") {
        const element = document.getElementById("glossary-data");
        if (element) configure(JSON.parse(element.textContent || "null"));
    }
    return {configure, spans, byRef, meaningIn, bands, mark, linked, linkedTitle, install, open, get terms() { return data.terms; }};
})();
