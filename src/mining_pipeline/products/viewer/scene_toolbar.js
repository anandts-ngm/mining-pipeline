// scene_toolbar.js is generated from scene_toolbar.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The words and tooltips of the toolbar, the action bar and the panel's own buttons. A control
   names what it does in ``data-tip`` (English, looked up in the page's dictionary) and its key,
   where it has one, in ``data-key``. An icon button (class ``icon``) or a compass letter (class
   ``letter``) shows no word of its own, so its tooltip is also its name for a screen reader; a
   button with a word keeps that word as its name and gets the tooltip as its description.

   The tooltip is the page's own rather than the browser's ``title``: the browser shows a title
   only to a mouse resting on the control, never to the keyboard, so the icon buttons would have
   no visible name for a reader moving through them with Tab. It shows at once when a control
   takes the keyboard's focus and after a short rest under the pointer, stays while the pointer
   moves onto it, and Esc, a press or leaving the control hides it. */
const SceneToolbar = (() => {
    const say = (text) => typeof SceneI18n !== "undefined" ? SceneI18n.t(text) : text;
    // How long the pointer rests on a control before its tooltip shows, and how long the tooltip
    // waits after the pointer leaves, so that the pointer can cross the gap onto it.
    const SHOW_MS = 400, HIDE_MS = 120;
    // The gap between a control and its tooltip, and the margin kept from the window's edges.
    const GAP = 6, MARGIN = 8;
    const named = (control) => control.classList.contains("icon") || control.classList.contains("letter");
    /** What a control's tooltip says, in the page's language. */
    function tip(control) { return say(control.dataset.tip || ""); }
    /** Names and describes every control under ``root`` that has a tooltip, in the page's language. */
    function relabel(root) {
        for (const control of root.querySelectorAll("[data-tip]")) {
            const text = tip(control);
            if (named(control)) {
                control.setAttribute("aria-label", text);
                control.removeAttribute("aria-description");
            }
            else
                control.setAttribute("aria-description", text);
            if (control.dataset.key)
                control.setAttribute("aria-keyshortcuts", control.dataset.key);
        }
    }
    /** Shows the tooltip of each control under ``root`` in ``tooltip``: below the control, or
        above it where the window has no room beneath, or beside it on its right (``side``
        ``right``), as for the strip of buttons along the page's left edge. */
    function install(root, tooltip, side = "below") {
        let owner = null, showing = 0, hiding = 0, pressed = 0;
        const controlOf = (target) => (target instanceof Element ? target.closest("[data-tip]") : null);
        const within = (value, size, room) => Math.max(MARGIN, Math.min(value, room - size - MARGIN));
        function place(control) {
            const box = control.getBoundingClientRect(), width = tooltip.offsetWidth, height = tooltip.offsetHeight;
            let left, top;
            if (side === "right") {
                left = within(box.right + GAP, width, window.innerWidth);
                top = within(box.top + box.height / 2 - height / 2, height, window.innerHeight);
            }
            else {
                left = within(box.left + box.width / 2 - width / 2, width, window.innerWidth);
                const below = box.bottom + GAP;
                top = below + height + MARGIN > window.innerHeight ? box.top - GAP - height : below;
            }
            tooltip.style.left = `${Math.round(left)}px`;
            tooltip.style.top = `${Math.round(top)}px`;
        }
        function show(control) {
            clearTimeout(showing);
            clearTimeout(hiding);
            const text = tip(control);
            if (!text || control.hidden) {
                hide();
                return;
            }
            owner = control;
            const words = document.createElement("span");
            words.textContent = text;
            tooltip.replaceChildren(words);
            if (control.dataset.key) {
                const key = document.createElement("kbd");
                key.textContent = control.dataset.key;
                tooltip.append(key);
            }
            tooltip.hidden = false;
            place(control);
        }
        function hide() { clearTimeout(showing); clearTimeout(hiding); owner = null; tooltip.hidden = true; }
        root.addEventListener("pointerover", event => {
            const control = controlOf(event.target);
            if (!control || control === owner || event.pointerType === "touch")
                return;
            clearTimeout(showing);
            clearTimeout(hiding);
            // Moving from one control to the next while a tooltip shows changes it at once.
            if (!tooltip.hidden)
                show(control);
            else
                showing = setTimeout(() => show(control), SHOW_MS);
        });
        root.addEventListener("pointerout", event => {
            const control = controlOf(event.target);
            if (!control || control.contains(event.relatedTarget))
                return;
            clearTimeout(showing);
            if (owner === control && document.activeElement !== control)
                hiding = setTimeout(hide, HIDE_MS);
        });
        tooltip.addEventListener("pointerenter", () => clearTimeout(hiding));
        tooltip.addEventListener("pointerleave", () => { if (owner && document.activeElement !== owner)
            hiding = setTimeout(hide, HIDE_MS); });
        // A press focuses the control too, and a tooltip opening under the reader's pointer as
        // the control acts would cover what it opens; only the keyboard's focus shows it.
        root.addEventListener("pointerdown", () => { pressed = performance.now(); hide(); });
        root.addEventListener("focusin", event => {
            const control = controlOf(event.target);
            if (control && performance.now() - pressed > 250)
                show(control);
        });
        root.addEventListener("focusout", event => { if (owner && !owner.contains(event.relatedTarget))
            hide(); });
        root.addEventListener("click", hide);
        // Esc hides the tooltip and goes on to whatever else it closes.
        window.addEventListener("keydown", event => { if (event.key === "Escape" && !tooltip.hidden)
            hide(); });
        window.addEventListener("resize", () => { if (owner)
            place(owner); });
        return { hide };
    }
    return { tip, relabel, install };
})();
