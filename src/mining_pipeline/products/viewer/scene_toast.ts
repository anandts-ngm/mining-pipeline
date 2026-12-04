// scene_toast.js is generated from scene_toast.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* Short messages that say an action was done (Link copied, Snapshot saved, a value copied from
   the details), as Blueprint's toasts: a card in its dark gray 3 with an icon, the message and a
   close button, stacked at the top middle of the page with the newest on top, at most MAX_SHOWN
   at once. Each leaves after TIMEOUT_MS, Blueprint's own, and waits while the pointer is on it,
   so it can be read to the end. The stack is a live region, so a screen reader reads each
   message as it comes. ``copy`` puts text on the clipboard, or, where the page may not use the
   clipboard (an address the browser does not trust), copies it from a selected text area as
   browsers did before the Clipboard API. */
const SceneToast = (() => {
    const TIMEOUT_MS = 5000, MAX_SHOWN = 3;
    type Options = {
        /** The element the toasts are stacked in. */
        host: HTMLElement;
        /** The close button's name, in the page's language when it is asked. */
        closeLabel: () => string;
    };
    function install(options: Options) {
        const {host} = options;
        host.setAttribute("role", "status"); host.setAttribute("aria-live", "polite");
        function show(message: string, icon = "tick-circle") {
            const toast = document.createElement("div"), mark = document.createElement("scene-icon"), text = document.createElement("span");
            const close = document.createElement("button"), cross = document.createElement("scene-icon");
            toast.className = "toast"; mark.setAttribute("name", icon); text.className = "toast-message"; text.textContent = message;
            close.type = "button"; close.className = "icon"; close.setAttribute("aria-label", options.closeLabel()); cross.setAttribute("name", "small-cross"); close.append(cross);
            toast.append(mark, text, close); host.prepend(toast);
            while (host.children.length > MAX_SHOWN) host.lastElementChild!.remove();
            let timer = setTimeout(() => toast.remove(), TIMEOUT_MS);
            close.addEventListener("click", () => { clearTimeout(timer); toast.remove(); });
            toast.addEventListener("pointerenter", () => clearTimeout(timer));
            toast.addEventListener("pointerleave", () => { clearTimeout(timer); timer = setTimeout(() => toast.remove(), TIMEOUT_MS); });
            return toast;
        }
        return {show};
    }
    async function copy(text: string) {
        try { await navigator.clipboard.writeText(text); return true; } catch { /* the clipboard may be closed to the page; the selection is tried instead */ }
        const area = document.createElement("textarea");
        area.value = text; area.setAttribute("readonly", ""); area.style.position = "fixed"; area.style.opacity = "0";
        document.body.append(area); area.select();
        let done = false;
        try { done = document.execCommand("copy"); } catch { done = false; }
        area.remove();
        return done;
    }
    return {install, copy, TIMEOUT_MS};
})();
