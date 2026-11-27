// scene_site.js is generated from scene_site.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The licence switcher and the licence's documents. A page a web server sends reads the manifest
   of the site it is on, site.json at the site's root, which `mining-pipeline site publish` and
   `site documents` write: every licence the site shows, with its names in each language, its path
   and its documents (its QGIS project and package PDFs). An arrow beside the licence's name in
   the toolbar then opens a menu of the licences, the page's own marked, and choosing another
   opens its page, the load bar (scene_loading.ts) saying how much of it has arrived; a
   Documents button opens the page's own licence's documents, a tab for each
   group the manifest files them in (the QGIS project, Magnetics, IP and so on): the QGIS project
   a download, each PDF opened in a new tab of the browser to read. A page opened from disk, or
   from a server without such a manifest, shows neither and nothing else changes; a licence
   without documents shows no Documents button. */
const SceneSite = (() => {
    type SiteDocument = {kind: string; group: string | null; title: string; runId: string; href: string; bytes: number | null};
    type SiteLicence = {licence: string; href: string; names: Record<string, string>; current: boolean;
        documents: SiteDocument[]; documentsHref: string | null};
    const FORMAT = 'mining-pipeline/site-1';
    const PROJECT = 'qgis-project';
    const OTHER = 'Other';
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
            const file = item as {kind?: unknown; group?: unknown; title?: unknown; run_id?: unknown; url?: unknown; bytes?: unknown};
            const target = sameOrigin(file.url, manifestAt, here);
            if (!target || typeof file.title !== 'string' || !file.title.trim()) continue;
            found.push({kind: typeof file.kind === 'string' ? file.kind : '', group: typeof file.group === 'string' && file.group.trim() ? file.group : null,
                title: file.title, runId: typeof file.run_id === 'string' ? file.run_id : '',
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

    // The mark a view's page puts first in its head: its own size in bytes
    // (scene_browser.render_scene_html).
    const PAGE_BYTES = /<meta name="mining-pipeline:page-bytes" content="(\d+)">/;
    // How far into a page that mark is looked for: its head comes first and is short.
    const HEAD_CHARS = 64 * 1024;

    /** Reads the page at ``href`` to its end, telling ``progress`` the share of it read each time
        more arrives, and resolves to its size in bytes. The size is the one the page's head
        gives, which counts the bytes as fetch hands them over, after the browser has undone any
        compression the server applied; for a page without one, the Content-Length of a body the
        server did not compress. A page whose size neither gives, a response that failed or one
        the browser may not keep (no-store) is left unread at once and resolves to null: the
        caller then opens it as any link, its bar without a share. */
    async function download(href: string, fetcher: typeof fetch, signal: AbortSignal, progress: (share: number) => void): Promise<number | null> {
        const response = await fetcher(href, {credentials: 'same-origin', signal});
        const kept = response.ok && !/no-store/i.test(response.headers.get('cache-control') || '');
        const reader = kept ? response.body?.getReader() : undefined;
        if (!reader) {
            await response.body?.cancel().catch(() => undefined);
            return null;
        }
        const encoding = (response.headers.get('content-encoding') || 'identity').trim().toLowerCase();
        const length = Number(response.headers.get('content-length'));
        let size = encoding === 'identity' && length > 0 ? length : 0, head: string | null = '', read = 0;
        const decoder = new TextDecoder();
        for (;;) {
            const {done, value} = await reader.read();
            if (done) break;
            read += value.byteLength;
            if (head !== null) {
                head += decoder.decode(value, {stream: true});
                const mark = PAGE_BYTES.exec(head);
                if (mark) size = Number(mark[1]);
                if (mark || head.length > HEAD_CHARS) head = null;
                if (head === null && !(size > 0)) {
                    await reader.cancel();
                    return null;
                }
            }
            if (size > 0) progress(Math.min(1, read / size));
        }
        return size > 0 ? size : null;
    }

    // The opening of another licence's page under way, which choosing another or Cancel stops.
    let leaving: AbortController | null = null;
    /** Opens ``item``'s page, the load bar saying how much of it has arrived, by fetching it whole
        and then following its link. The browser keeps what fetch read in its HTTP cache, under
        the key the link's navigation uses (the same address on the page's own origin), and the
        navigation takes it from there: at once while the cache holds it fresh, else after asking
        the server whether it changed, which a static server answers with 304 Not Modified and no
        body (the site's nginx marks its pages no-cache, so the navigation always asks); either
        way the page crosses the network once. That holds wherever the browser keeps the
        response: one marked no-store is not read here (download), and a page larger than a
        browser keeps in its cache (Chrome keeps no entry larger than a share of its cache, which
        it sizes by the free disk; Firefox none above 50 MB by default) is downloaded again as it
        opens, which no page can find out beforehand. Cancel or Esc stops the fetch, or the
        navigation once it has begun, and leaves this page as it was. */
    function leave(item: SiteLicence) {
        leaving?.abort();
        const own = new AbortController();
        leaving = own;
        let navigating = false;
        SceneLoading.open(item.names, () => {
            own.abort();
            if (navigating) window.stop();
            if (leaving === own) leaving = null;
            document.getElementById('licence-switch')?.focus();
        });
        const go = () => {
            if (own.signal.aborted) return;
            navigating = true;
            window.location.assign(item.href);
        };
        download(item.href, (...args) => fetch(...args), own.signal, share => { if (!own.signal.aborted) SceneLoading.read(share); }).then(go, go);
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
                link.dataset.licence = item.licence;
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
        // Choosing the page's own licence only closes the menu; another opens that licence's page
        // with its load bar. A click asking for a new tab or window is the browser's to follow.
        menu.addEventListener('click', event => {
            const link = (event.target as Element).closest<HTMLAnchorElement>('a');
            if (!link) return;
            if (link.hasAttribute('aria-current')) { event.preventDefault(); open(false); return; }
            const item = found.find(each => each.licence === link.dataset.licence);
            if (!item || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            open(false);
            leave(item);
        });
        document.addEventListener('click', event => { if (!menu.hidden && !menu.contains(event.target as Node)) open(false); });
        // A page the browser brings back from its memory with Back, after a licence was opened
        // from it, still shows the bar it was left with.
        window.addEventListener('pageshow', event => {
            if (!event.persisted || !leaving) return;
            leaving.abort();
            leaving = null;
            SceneLoading.close();
        });
        SceneI18n.onChange(render);
        render();
        title.classList.add('switchable');
        button.hidden = false;
    }

    // A file's size as the documents page gives it: 96.4 MB, or 512 kB below a megabyte.
    function sizeText(bytes: number) {
        return bytes >= 1e6 ? `${(bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1e3))} kB`;
    }

    // The documents by group, in the order the manifest first lists each group, which is the
    // order `site documents` gives the groups; a document without a group goes under Other, last.
    // Null when no document has a group: a manifest written before documents had groups, whose
    // documents are shown as one list.
    function groups(listed: SiteDocument[]): [string, SiteDocument[]][] | null {
        if (!listed.some(item => item.group)) return null;
        const found = new Map<string, SiteDocument[]>();
        for (const item of listed) {
            const group = item.group || OTHER;
            found.set(group, [...(found.get(group) || []), item]);
        }
        return [...found].sort((a, b) => Number(a[0] === OTHER) - Number(b[0] === OTHER));
    }

    // A list of documents: the QGIS project in the page's words, each PDF by its title as
    // recorded, each with its size.
    function documentList(listed: SiteDocument[]) {
        const list = document.createElement('ul');
        list.append(...listed.map(item => {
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
        return list;
    }

    // The Documents button and its panel, once the page knows its own licence's documents: a tab
    // for each group with its count, showing that group's documents, and a link to the documents
    // page.
    function offerDocuments(own: SiteLicence | undefined) {
        const button = document.getElementById('documents-open'), panel = document.getElementById('documents-panel');
        if (!own || !own.documents.length || !button || !panel) return;
        // The group last shown, kept while the page is open; the first group until one is chosen.
        let chosen: string | null = null;
        const tabs = () => Array.from(panel.querySelectorAll<HTMLButtonElement>('[role=tab]'));
        const links = () => Array.from(panel.querySelectorAll<HTMLAnchorElement>('a')).filter(link => !link.closest('[role=tabpanel][hidden]'));
        const selected = () => tabs().find(tab => tab.getAttribute('aria-selected') === 'true');
        // Shows ``tab``'s group alone. Only the selected tab is in the page's Tab order; the arrow
        // keys move between the tabs.
        function select(tab: HTMLButtonElement, focus = false) {
            for (const each of tabs()) {
                const on = each === tab;
                each.setAttribute('aria-selected', String(on));
                each.tabIndex = on ? 0 : -1;
                document.getElementById(each.getAttribute('aria-controls') || '')!.hidden = !on;
            }
            chosen = tab.dataset.group || null;
            if (focus) tab.focus();
        }
        function render() {
            const heading = document.createElement('h2');
            heading.id = 'documents-heading';
            heading.textContent = say('Documents');
            const parts: HTMLElement[] = [heading], grouped = groups(own!.documents);
            if (!grouped) parts.push(documentList(own!.documents));
            else {
                const bar = document.createElement('div');
                bar.className = 'tabs';
                bar.setAttribute('role', 'tablist');
                bar.setAttribute('aria-labelledby', heading.id);
                parts.push(bar);
                grouped.forEach(([group, listed], i) => {
                    const tab = document.createElement('button'), count = document.createElement('small'), sheet = document.createElement('div');
                    tab.type = 'button';
                    tab.id = `documents-tab-${i}`;
                    tab.dataset.group = group;
                    tab.setAttribute('role', 'tab');
                    tab.setAttribute('aria-controls', `documents-group-${i}`);
                    count.textContent = String(listed.length);
                    tab.append(say(group), ' ', count);
                    sheet.id = `documents-group-${i}`;
                    sheet.setAttribute('role', 'tabpanel');
                    sheet.setAttribute('aria-labelledby', tab.id);
                    sheet.append(documentList(listed));
                    bar.append(tab);
                    parts.push(sheet);
                });
            }
            if (own!.documentsHref) {
                const all = document.createElement('a');
                all.className = 'all';
                all.href = own!.documentsHref;
                all.textContent = say('All documents, with their checksums');
                parts.push(all);
            }
            panel!.replaceChildren(...parts);
            const row = tabs();
            if (row.length) select(row.find(tab => tab.dataset.group === chosen) || row[0]!);
        }
        function open(shown: boolean, focus = false) {
            panel!.hidden = !shown;
            button!.setAttribute('aria-expanded', String(shown));
            if (!shown) return;
            const right = button!.getBoundingClientRect().right;
            panel!.style.left = `${Math.max(0, Math.min(right - panel!.offsetWidth, window.innerWidth - panel!.offsetWidth))}px`;
            if (focus) (selected() || links()[0])?.focus();
        }
        button.addEventListener('click', event => { event.stopPropagation(); open(button.getAttribute('aria-expanded') !== 'true'); });
        button.addEventListener('keydown', event => {
            if (event.key === 'ArrowDown') open(true, true);
            else if (event.key === 'Escape' && !panel.hidden) open(false);
            else return;
            event.preventDefault(); event.stopPropagation();
        });
        // A tab is chosen in place, never drawn again: the click then still lands inside the
        // panel, which a click outside would close.
        panel.addEventListener('click', event => {
            const tab = (event.target as Element).closest<HTMLButtonElement>('[role=tab]');
            if (tab) select(tab);
        });
        panel.addEventListener('keydown', event => {
            const items = links(), at = items.indexOf(document.activeElement as HTMLAnchorElement);
            const row = tabs(), on = row.findIndex(tab => tab.getAttribute('aria-selected') === 'true');
            if (event.key === 'Escape') { open(false); button.focus(); }
            else if (event.key === 'ArrowDown') items[at < 0 ? 0 : (at + 1) % items.length]?.focus();
            else if (event.key === 'ArrowUp') items[at < 0 ? items.length - 1 : (at + items.length - 1) % items.length]?.focus();
            else if (row.length && (event.key === 'ArrowRight' || event.key === 'ArrowLeft'))
                select(row[(on + (event.key === 'ArrowRight' ? 1 : row.length - 1)) % row.length]!, true);
            else return;
            // A key the panel answers goes no further, so its Esc does not also close the details.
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

    return {manifestUrl, licences, load, install, sizeText, groups, download, get ready() { return ready; }};
})();
