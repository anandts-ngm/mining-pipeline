// scene_site.js is generated from scene_site.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The licence switcher and the licence's documents. A page a web server sends reads the manifest
   of the site it is on, site.json at the site's root, which `mining-pipeline site publish` and
   `site documents` write: every licence the site shows, with its names in each language, its path
   and its documents (its QGIS project and package PDFs). An arrow beside the licence's name in
   the toolbar then opens a menu of the licences, the page's own marked, and choosing another
   opens its page; a Documents button opens a list of the page's own licence's documents: the QGIS
   project a download, each PDF opened in a new tab of the browser to read. A page opened from disk, or from a server without such a manifest, shows neither and
   nothing else changes; a licence without documents shows no Documents button. */
const SceneSite = (() => {
    type SiteDocument = {kind: string; title: string; runId: string; href: string; bytes: number | null};
    type SiteLicence = {licence: string; href: string; names: Record<string, string>; current: boolean;
        documents: SiteDocument[]; documentsHref: string | null};
    const FORMAT = 'mining-pipeline/site-1';
    const PROJECT = 'qgis-project';
    const say = SceneI18n.t;
    let ready: Promise<SiteLicence[]> = Promise.resolve([]);

    // Where the manifest of the site that sent ``page`` is, or null for a page no web server sent.
    function manifestUrl(page: string): string | null {
        let url: URL;
        try { url = new URL(page); } catch { return null; }
        if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
        return new URL('/site.json', url).href;
    }

    // An address the manifest gives, on the page's own server, or null.
    function sameOrigin(path: unknown, manifestAt: string, here: URL): URL | null {
        if (typeof path !== 'string') return null;
        try { const target = new URL(path, manifestAt); return target.origin === here.origin ? target : null; } catch { return null; }
    }

    // The documents a licence's entry lists, each with its address on the page's own server; one
    // without an address there, or without a title, is left out.
    function documents(listed: unknown, manifestAt: string, here: URL): {documents: SiteDocument[]; documentsHref: string | null} {
        if (!listed || typeof listed !== 'object') return {documents: [], documentsHref: null};
        const shelf = listed as {path?: unknown; files?: unknown}, found: SiteDocument[] = [];
        for (const item of Array.isArray(shelf.files) ? shelf.files as unknown[] : []) {
            if (!item || typeof item !== 'object') continue;
            const file = item as {kind?: unknown; title?: unknown; run_id?: unknown; url?: unknown; bytes?: unknown};
            const target = sameOrigin(file.url, manifestAt, here);
            if (!target || typeof file.title !== 'string' || !file.title.trim()) continue;
            found.push({kind: typeof file.kind === 'string' ? file.kind : '', title: file.title, runId: typeof file.run_id === 'string' ? file.run_id : '',
                href: target.href, bytes: typeof file.bytes === 'number' && Number.isFinite(file.bytes) ? file.bytes : null});
        }
        return {documents: found, documentsHref: found.length ? sameOrigin(shelf.path, manifestAt, here)?.href ?? null : null};
    }

    // The licences ``manifest`` lists, each with the address of its page on the page's own server,
    // the page's own licence being the one whose path holds the page. A manifest of another kind
    // lists none.
    function licences(manifest: unknown, manifestAt: string, page: string): SiteLicence[] {
        if (!manifest || typeof manifest !== 'object') return [];
        const site = manifest as {format?: unknown; licences?: unknown};
        if (site.format !== FORMAT || !Array.isArray(site.licences)) return [];
        const here = new URL(page), found: (SiteLicence & {path: string})[] = [];
        for (const item of site.licences as unknown[]) {
            if (!item || typeof item !== 'object') continue;
            const entry = item as {licence?: unknown; path?: unknown; names?: unknown; documents?: unknown};
            if (typeof entry.licence !== 'string') continue;
            const target = sameOrigin(entry.path, manifestAt, here);
            if (!target) continue;
            const names: Record<string, string> = {};
            if (entry.names && typeof entry.names === 'object') {
                for (const [language, name] of Object.entries(entry.names)) if (typeof name === 'string' && name.trim()) names[language] = name;
            }
            found.push({licence: entry.licence, href: target.href, names, current: false, path: target.pathname, ...documents(entry.documents, manifestAt, here)});
        }
        const own = found.filter(item => here.pathname.startsWith(item.path)).sort((a, b) => b.path.length - a.path.length)[0];
        return found.map(item => ({licence: item.licence, href: item.href, names: item.names, current: item === own,
            documents: item.documents, documentsHref: item.documentsHref}));
    }

    // The licences of the site that sent ``page``; none when no manifest can be read.
    function load(page: string, fetcher: typeof fetch): Promise<SiteLicence[]> {
        const at = manifestUrl(page);
        if (!at) return Promise.resolve([]);
        return fetcher(at, {cache: 'no-cache', credentials: 'same-origin'})
            .then(response => (response.ok ? response.json() : null))
            .then(manifest => licences(manifest, at, page))
            .catch(() => []);
    }

    function name(item: SiteLicence) {
        const language = SceneI18n.language;
        return item.names[language] ? {text: item.names[language], language} : {text: item.names.en || item.licence, language: 'en'};
    }

    // The arrow and its menu, once the page knows its site's licences.
    function attach(found: SiteLicence[]) {
        const button = document.getElementById('licence-switch'), menu = document.getElementById('licence-menu');
        const title = document.getElementById('toolbar-title');
        if (!found.length || !button || !menu || !title) return;
        const links = () => Array.from(menu.querySelectorAll<HTMLAnchorElement>('a'));
        function render() {
            menu!.replaceChildren(...found.map(item => {
                const link = document.createElement('a'), shown = name(item);
                link.href = item.href;
                link.setAttribute('role', 'menuitem');
                link.lang = shown.language;
                link.textContent = shown.text;
                if (item.current) link.setAttribute('aria-current', 'page');
                return link;
            }));
            button!.setAttribute('aria-label', say('Change licence'));
        }
        function open(shown: boolean, focus = false) {
            menu!.hidden = !shown;
            button!.setAttribute('aria-expanded', String(shown));
            if (!shown) return;
            menu!.style.left = `${Math.max(0, title!.getBoundingClientRect().left)}px`;
            if (focus) (links().find(link => link.hasAttribute('aria-current')) || links()[0])?.focus();
        }
        const toggle = (event: Event) => { event.stopPropagation(); open(button.getAttribute('aria-expanded') !== 'true'); };
        button.addEventListener('click', toggle);
        title.addEventListener('click', toggle);
        button.addEventListener('keydown', event => {
            if (event.key === 'ArrowDown') open(true, true);
            else if (event.key === 'Escape' && !menu.hidden) open(false);
            else return;
            event.preventDefault(); event.stopPropagation();
        });
        menu.addEventListener('keydown', event => {
            const items = links(), at = items.indexOf(document.activeElement as HTMLAnchorElement);
            if (event.key === 'Escape') { open(false); button.focus(); }
            else if (event.key === 'ArrowDown') items[(at + 1) % items.length]?.focus();
            else if (event.key === 'ArrowUp') items[(at + items.length - 1) % items.length]?.focus();
            else return;
            // A key the menu answers goes no further, so its Esc does not also close the details.
            event.preventDefault(); event.stopPropagation();
        });
        // Choosing the page's own licence only closes the menu; another opens that licence's page.
        menu.addEventListener('click', event => {
            if ((event.target as Element).closest('a')?.hasAttribute('aria-current')) { event.preventDefault(); open(false); }
        });
        document.addEventListener('click', event => { if (!menu.hidden && !menu.contains(event.target as Node)) open(false); });
        SceneI18n.onChange(render);
        render();
        title.classList.add('switchable');
        button.hidden = false;
    }

    // A file's size as the documents page gives it: 96.4 MB, or 512 kB below a megabyte.
    function sizeText(bytes: number) {
        return bytes >= 1e6 ? `${(bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1e3))} kB`;
    }

    // The Documents button and its list, once the page knows its own licence's documents: the
    // QGIS project in the page's words, each PDF by its title as recorded, each with its size.
    function offerDocuments(own: SiteLicence | undefined) {
        const button = document.getElementById('documents-open'), panel = document.getElementById('documents-panel');
        if (!own || !own.documents.length || !button || !panel) return;
        const links = () => Array.from(panel.querySelectorAll<HTMLAnchorElement>('a'));
        function render() {
            const heading = document.createElement('h2'), list = document.createElement('ul');
            heading.id = 'documents-heading';
            heading.textContent = say('Documents');
            list.append(...own!.documents.map(item => {
                const entry = document.createElement('li'), link = document.createElement('a');
                const label = document.createElement('span'), size = document.createElement('small');
                link.className = 'document';
                link.href = item.href;
                // A PDF opens in the browser to be read; the project, a zip, can only be saved.
                if (item.kind === PROJECT) link.download = '';
                else { link.target = '_blank'; link.rel = 'noopener'; }
                label.textContent = item.kind === PROJECT ? say('QGIS project') : item.title;
                size.textContent = item.bytes === null ? '' : sizeText(item.bytes);
                link.append(label, size);
                entry.append(link);
                return entry;
            }));
            const parts: HTMLElement[] = [heading, list];
            if (own!.documentsHref) {
                const all = document.createElement('a');
                all.className = 'all';
                all.href = own!.documentsHref;
                all.textContent = say('All documents, with their checksums');
                parts.push(all);
            }
            panel!.replaceChildren(...parts);
        }
        function open(shown: boolean, focus = false) {
            panel!.hidden = !shown;
            button!.setAttribute('aria-expanded', String(shown));
            if (!shown) return;
            const right = button!.getBoundingClientRect().right;
            panel!.style.left = `${Math.max(0, Math.min(right - panel!.offsetWidth, window.innerWidth - panel!.offsetWidth))}px`;
            if (focus) links()[0]?.focus();
        }
        button.addEventListener('click', event => { event.stopPropagation(); open(button.getAttribute('aria-expanded') !== 'true'); });
        button.addEventListener('keydown', event => {
            if (event.key === 'ArrowDown') open(true, true);
            else if (event.key === 'Escape' && !panel.hidden) open(false);
            else return;
            event.preventDefault(); event.stopPropagation();
        });
        panel.addEventListener('keydown', event => {
            const items = links(), at = items.indexOf(document.activeElement as HTMLAnchorElement);
            if (event.key === 'Escape') { open(false); button.focus(); }
            else if (event.key === 'ArrowDown') items[(at + 1) % items.length]?.focus();
            else if (event.key === 'ArrowUp') items[(at + items.length - 1) % items.length]?.focus();
            else return;
            // A key the list answers goes no further, so its Esc does not also close the details.
            event.preventDefault(); event.stopPropagation();
        });
        document.addEventListener('click', event => { if (!panel.hidden && !panel.contains(event.target as Node)) open(false); });
        SceneI18n.onChange(render);
        render();
        button.hidden = false;
    }

    // Starts reading the site's manifest for the page at ``page``; ``ready`` settles when the
    // switcher and the Documents button are shown or known to stay hidden.
    function install(page: string) {
        ready = load(page, (...args) => fetch(...args)).then(found => {
            attach(found);
            offerDocuments(found.find(item => item.current));
            return found;
        });
        return ready;
    }

    return {manifestUrl, licences, load, install, sizeText, get ready() { return ready; }};
})();
