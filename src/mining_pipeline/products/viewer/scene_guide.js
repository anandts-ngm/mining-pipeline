// scene_guide.js is generated from scene_guide.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* A short guide for a reader opening a 3-D view for the first time: three cards, one after the
   other, in a frame at the top right of the scene. The first tells anomaly bodies from model
   shells and drill holes, the second says what a body's colour and glow mean, and the third how
   to read the support ratio and the weights, in the JORC Code's terms: a geophysical anomaly is
   not mineralisation, and the scores are exploration results, not a chance of a deposit.

   The frame is not modal and takes no focus, so the view can be used while it shows. Closing it
   at any card, or finishing it, records in the browser's storage that the reader has seen it, so
   it does not open by itself again in this browser, on this view or another; the keyboard
   shortcuts' dialog (?) and About open it again at its first card. Where the browser refuses its
   storage, the guide opens each time the page does. */
const SceneGuide = (() => {
    const say = SceneI18n.t, format = SceneI18n.format;
    const KEY = "mining-pipeline.scene.guide";
    /** Each card: its title and its rows, a term and what the reader should know of it. A row
        about the bands of evidence holds their bounds as slots, which the page fills from the
        bounds it carries (SceneGlossary.bands). */
    const CARDS = [
        { title: "What the view shows", rows: [
                ["Anomaly bodies", "The bodies a deposit-hypotheses run ranked, each drawn on the cells of the inversion model it was found in and labelled with its rank in its area, its leading deposit model and that model's support ratio. B lists them by rank."],
                ["Model shells", "The surfaces of an inversion model at one level of its property, such as susceptibility or chargeability. They open hidden; an anomaly body is a piece of a shell of its inversion, and that shell's details name the bodies it holds."],
                ["Drill holes", "Drilled holes along their surveyed paths and proposed holes along their planned ones; their details give what was recorded along them."],
                ["Pointer", "Move the pointer over a feature for a card of it, and click it for its details."],
            ] },
        { title: "What the colour and the glow mean", rows: [
                ["Anomaly bodies", "Filled in the colour of their leading deposit model, as the legend shows; with Colour bodies by deposit model off, under Display, in the colour of what was measured: chargeability yellow, magnetics red."],
                ["Model shells", "Coloured by their level on their quantity's fixed scale, so one colour is one value in every shell and area."],
                ["Glow", "A body glows white as strongly as its leading deposit model's weighted support ratio against barren ground: none below {0}, faint from {1} (positive evidence), bright from {2} (strong), brightest from {3} (very strong). The glow says how strong the evidence is, not how much metal a body holds."],
            ] },
        { title: "How to read the scores", rows: [
                ["Support ratio", "How many times better a body's evidence fits its leading deposit model than barren ground, each kind of evidence weighted by its reliability, so it is not a Bayes factor; its bands follow Kass and Raftery's (1995) categories for one as a convention. The bodies of each area are ranked by it."],
                ["Weights", "Each model's share of the weight among the models its run scored, barren ground among them. They rest on assumed starting weights (the licence's priors) and on drafted likelihoods, so they are not a calibrated chance."],
                ["Exploration results", "Under the JORC Code these are exploration results: a geophysical anomaly is not mineralisation, a body is not a deposit, and no score here is a chance that a deposit exists."],
            ] },
    ];
    function install(options) {
        const { frame } = options;
        let at = 0;
        function seen() { try {
            return localStorage.getItem(KEY) === "seen";
        }
        catch {
            return false;
        } }
        function button(text, act, id) {
            const made = document.createElement("button");
            made.type = "button";
            made.id = id;
            made.textContent = say(text);
            made.addEventListener("click", act);
            return made;
        }
        function render() {
            const card = CARDS[at], header = document.createElement("div"), title = document.createElement("h2"), rows = document.createElement("dl");
            const footer = document.createElement("div"), step = document.createElement("span"), close = document.createElement("button");
            header.className = "guide-header";
            title.id = "guide-title";
            title.textContent = say(card.title);
            close.type = "button";
            close.id = "guide-close";
            close.className = "icon";
            close.dataset.tip = "Close the guide";
            const cross = document.createElement("scene-icon");
            cross.setAttribute("name", "small-cross");
            close.append(cross);
            close.addEventListener("click", dismiss);
            header.append(title, close);
            for (const [term, text] of card.rows) {
                const name = document.createElement("dt"), said = document.createElement("dd");
                name.textContent = say(term);
                said.textContent = /\{\d\}/.test(text) ? SceneGlossary.bands(text) : say(text);
                rows.append(name, said);
            }
            SceneGlossary.mark(rows, true);
            footer.className = "guide-footer";
            step.className = "guide-step";
            step.textContent = format("{0} of {1}", at + 1, CARDS.length);
            footer.append(step);
            if (at > 0)
                footer.append(button("Back", () => turn(at - 1), "guide-back"));
            footer.append(at < CARDS.length - 1 ? button("Next", () => turn(at + 1), "guide-next") : button("Done", dismiss, "guide-done"));
            frame.replaceChildren(header, rows, footer);
            SceneToolbar.relabel(frame);
        }
        function turn(card) {
            const focused = frame.contains(document.activeElement);
            at = card;
            render();
            options.changed?.();
            if (focused)
                frame.querySelector("#guide-next, #guide-done")?.focus();
        }
        function open() { at = 0; render(); frame.hidden = false; }
        /** Opens the guide at its first card. */
        function show() { open(); options.changed?.(); }
        function dismiss() {
            frame.hidden = true;
            try {
                localStorage.setItem(KEY, "seen");
            }
            catch { /* storage refused: it opens again next time */ }
            options.changed?.();
        }
        frame.addEventListener("keydown", event => { if (event.key === "Escape") {
            event.stopPropagation();
            dismiss();
        } });
        if (!seen())
            open();
        return {
            show, dismiss,
            /** Writes the open card again in the reader's language. */
            relabel: () => { if (!frame.hidden)
                render(); },
            get open() { return !frame.hidden; },
        };
    }
    return { install, KEY, CARDS: CARDS.length };
})();
