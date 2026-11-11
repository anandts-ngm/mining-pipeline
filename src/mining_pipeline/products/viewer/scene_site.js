// scene_site.js is generated from scene_site.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The licence switcher. A page a web server sends reads the manifest of the site it is on,
   site.json at the site's root, which `mining-pipeline site publish` writes: every licence the
   site shows, with its names in each language and its path. An arrow beside the licence's name in
   the toolbar then opens a menu of them, the page's own licence marked, and choosing another
   opens its page. A page opened from disk, or from a server without such a manifest, shows no
   arrow and nothing else changes. */
const SceneSite = (() => {
    const FORMAT = 'mining-pipeline/site-1';
    const say = SceneI18n.t;
    let ready = Promise.resolve([]);
    // Where the manifest of the site that sent ``page`` is, or null for a page no web server sent.
    function manifestUrl(page) {
        let url;
        try {
            url = new URL(page);
        }
        catch {
            return null;
        }
        if (url.protocol !== 'http:' && url.protocol !== 'https:')
            return null;
        return new URL('/site.json', url).href;
    }
    // The licences ``manifest`` lists, each with the address of its page on the page's own server,
    // the page's own licence being the one whose path holds the page. A manifest of another kind
    // lists none.
    function licences(manifest, manifestAt, page) {
        if (!manifest || typeof manifest !== 'object')
            return [];
        const site = manifest;
        if (site.format !== FORMAT || !Array.isArray(site.licences))
            return [];
        const here = new URL(page), found = [];
        for (const item of site.licences) {
            if (!item || typeof item !== 'object')
                continue;
            const entry = item;
            if (typeof entry.licence !== 'string' || typeof entry.path !== 'string')
                continue;
            let target;
            try {
                target = new URL(entry.path, manifestAt);
            }
            catch {
                continue;
            }
            if (target.origin !== here.origin)
                continue;
            const names = {};
            if (entry.names && typeof entry.names === 'object') {
                for (const [language, name] of Object.entries(entry.names))
                    if (typeof name === 'string' && name.trim())
                        names[language] = name;
            }
            found.push({ licence: entry.licence, href: target.href, names, current: false, path: target.pathname });
        }
        const own = found.filter(item => here.pathname.startsWith(item.path)).sort((a, b) => b.path.length - a.path.length)[0];
        return found.map(({ licence, href, names }, index) => ({ licence, href, names, current: found[index] === own }));
    }
    // The licences of the site that sent ``page``; none when no manifest can be read.
    function load(page, fetcher) {
        const at = manifestUrl(page);
        if (!at)
            return Promise.resolve([]);
        return fetcher(at, { cache: 'no-cache', credentials: 'same-origin' })
            .then(response => (response.ok ? response.json() : null))
            .then(manifest => licences(manifest, at, page))
            .catch(() => []);
    }
    function name(item) {
        const language = SceneI18n.language;
        return item.names[language] ? { text: item.names[language], language } : { text: item.names.en || item.licence, language: 'en' };
    }
    // The arrow and its menu, once the page knows its site's licences.
    function attach(found) {
        const button = document.getElementById('licence-switch'), menu = document.getElementById('licence-menu');
        const title = document.getElementById('toolbar-title');
        if (!found.length || !button || !menu || !title)
            return;
        const links = () => Array.from(menu.querySelectorAll('a'));
        function render() {
            menu.replaceChildren(...found.map(item => {
                const link = document.createElement('a'), shown = name(item);
                link.href = item.href;
                link.setAttribute('role', 'menuitem');
                link.lang = shown.language;
                link.textContent = shown.text;
                if (item.current)
                    link.setAttribute('aria-current', 'page');
                return link;
            }));
            button.setAttribute('aria-label', say('Change licence'));
        }
        function open(shown, focus = false) {
            menu.hidden = !shown;
            button.setAttribute('aria-expanded', String(shown));
            if (!shown)
                return;
            menu.style.left = `${Math.max(0, title.getBoundingClientRect().left)}px`;
            if (focus)
                (links().find(link => link.hasAttribute('aria-current')) || links()[0])?.focus();
        }
        const toggle = (event) => { event.stopPropagation(); open(button.getAttribute('aria-expanded') !== 'true'); };
        button.addEventListener('click', toggle);
        title.addEventListener('click', toggle);
        button.addEventListener('keydown', event => {
            if (event.key === 'ArrowDown')
                open(true, true);
            else if (event.key === 'Escape' && !menu.hidden)
                open(false);
            else
                return;
            event.preventDefault();
            event.stopPropagation();
        });
        menu.addEventListener('keydown', event => {
            const items = links(), at = items.indexOf(document.activeElement);
            if (event.key === 'Escape') {
                open(false);
                button.focus();
            }
            else if (event.key === 'ArrowDown')
                items[(at + 1) % items.length]?.focus();
            else if (event.key === 'ArrowUp')
                items[(at + items.length - 1) % items.length]?.focus();
            else
                return;
            // A key the menu answers goes no further, so its Esc does not also close the details.
            event.preventDefault();
            event.stopPropagation();
        });
        // Choosing the page's own licence only closes the menu; another opens that licence's page.
        menu.addEventListener('click', event => {
            if (event.target.closest('a')?.hasAttribute('aria-current')) {
                event.preventDefault();
                open(false);
            }
        });
        document.addEventListener('click', event => { if (!menu.hidden && !menu.contains(event.target))
            open(false); });
        SceneI18n.onChange(render);
        render();
        title.classList.add('switchable');
        button.hidden = false;
    }
    // Starts reading the site's manifest for the page at ``page``; ``ready`` settles when the
    // switcher is shown or known to stay hidden.
    function install(page) {
        ready = load(page, (...args) => fetch(...args)).then(found => { attach(found); return found; });
        return ready;
    }
    return { manifestUrl, licences, load, install, get ready() { return ready; } };
})();
