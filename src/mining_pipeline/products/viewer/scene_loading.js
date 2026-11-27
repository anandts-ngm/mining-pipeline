// scene_loading.js is generated from scene_loading.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The load bar. A view is one page of tens of megabytes, most of it the scene's data, which can
   take seconds to arrive and seconds more to start, so the bar and this script come first in the
   page, before the data, and the bar shows from the first bytes the browser draws:
   - while the page is read, the share of its bytes read so far. The page's data is cut into
     parts, each followed by a short script (``read``) giving the share of the page's bytes before
     it, which the browser runs once it has read that far (scene_browser.render_scene_html);
   - once all its data is read (``prepare``), that the view is being prepared, without a share,
     since the page cannot measure its own start-up;
   - and it is gone once the view is drawn (``ready``), or once the page has stopped starting
     without being drawn: without WebGL the page says so itself, and after an error the bar's
     place is taken by the error.
   The licence switcher (scene_site.ts) shows the same bar while it fetches the page of the
   licence chosen (``open``, ``read``, ``close``), with a Cancel button that Esc also presses.
   Without a share the bar moves to show the page is still at work, except where the reader asks
   for less motion. */
const SceneLoading = (() => {
    const host = document.getElementById('page-load'), title = document.getElementById('page-load-name');
    const bar = document.getElementById('page-load-bar'), status = document.getElementById('page-load-status');
    const cancel = document.getElementById('page-load-cancel');
    // The names of the licence whose page is opening, by language, as the page or the site's
    // manifest gives them; none where neither does.
    function namesOf(text) {
        try {
            const value = JSON.parse(text || '{}');
            if (value && typeof value === 'object')
                return Object.fromEntries(Object.entries(value).filter(([, name]) => typeof name === 'string' && name.trim()));
        }
        catch { }
        return {};
    }
    // The share of the page read, null while it is not known; whether all of it is read and the
    // view is being prepared; what Cancel does, null where nothing can be cancelled; whether the
    // view was drawn, and the first error raised while it was not.
    let names = namesOf(host?.dataset.names), share = null, preparing = false;
    let cancelled = null, drawn = false, failure = null;
    function render() {
        if (!host || !title || !bar || !status || !cancel)
            return;
        const name = names[SceneI18n.language] || names.en;
        title.textContent = name ? SceneI18n.format('Opening {0}…', name) : SceneI18n.t('Opening the view…');
        const percent = share === null || preparing ? null : Math.floor(share * 100);
        const said = preparing ? SceneI18n.t('Preparing the view…') : percent === null ? '' : `${percent} %`;
        status.textContent = said;
        bar.classList.toggle('indeterminate', percent === null);
        bar.style.setProperty('--share', percent === null ? '0' : String(share));
        if (percent === null)
            bar.removeAttribute('aria-valuenow');
        else
            bar.setAttribute('aria-valuenow', String(percent));
        if (said)
            bar.setAttribute('aria-valuetext', said);
        else
            bar.removeAttribute('aria-valuetext');
        cancel.textContent = SceneI18n.t('Cancel');
    }
    /** The share of the page read so far, from 0 to 1. */
    function read(value) {
        share = Math.min(1, Math.max(0, value));
        render();
    }
    /** All the page's data is read and the view is being prepared. */
    function prepare() {
        preparing = true;
        render();
    }
    /** The bar goes, with its Cancel button. */
    function close() {
        cancelled = null;
        if (cancel)
            cancel.hidden = true;
        if (host)
            host.hidden = true;
    }
    /** The view is drawn: the bar goes. */
    function ready() {
        drawn = true;
        close();
    }
    /** The bar for the page of another licence, of ``next`` names, which the switcher is
        fetching; Cancel and Esc call ``stop``, after the bar has gone. */
    function open(next, stop) {
        names = next;
        share = null;
        preparing = false;
        cancelled = stop;
        if (cancel)
            cancel.hidden = false;
        if (host)
            host.hidden = false;
        render();
        cancel?.focus();
    }
    function cancelling() {
        const stop = cancelled;
        if (!stop)
            return;
        close();
        stop();
    }
    cancel?.addEventListener('click', cancelling);
    // Esc cancels the opening before the page's own Esc closes a panel or a selection: this
    // listener, on the window's capturing phase, hears the key first.
    window.addEventListener('keydown', event => {
        if (event.key !== 'Escape' || !cancelled)
            return;
        event.preventDefault();
        event.stopPropagation();
        cancelling();
    }, true);
    // The page starts in its last script, which runs whole before the document is loaded, so
    // by then the view is drawn or will not be. A page that stopped without drawing it does not
    // keep a bar that claims it is still at work.
    window.addEventListener('error', event => {
        if (!drawn && failure === null)
            failure = event.message || String(event.error);
    });
    document.addEventListener('DOMContentLoaded', () => {
        if (drawn)
            return;
        close();
        const warning = document.getElementById('warn');
        if (failure === null || !warning)
            return;
        warning.hidden = false;
        warning.textContent = SceneI18n.format('The view could not be opened: {0}', failure);
    });
    SceneI18n.onChange(render);
    render();
    return { read, prepare, ready, open, close };
})();
