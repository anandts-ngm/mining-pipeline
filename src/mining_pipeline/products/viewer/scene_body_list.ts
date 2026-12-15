// scene_body_list.js is generated from scene_body_list.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The ranked anomaly bodies: a panel of the action bar listing the deposit-hypothesis bodies of
   the scene (each body with a ``deposit`` record) in one table, a group of rows for each detail
   area in the scene's order and the bodies its run ranked across the licence outside every
   detail area last, under "Outside the detail areas". Each row gives a body's rank, its id, its
   leading deposit model by its short name, that model's weighted support ratio against barren ground as the
   run's packages print it, barren ground's relative weight, its recorded depth to top and its
   volume, all as the scene records them from the run: nothing is worked out here. A column's
   heading sorts the bodies of every area by it, a second press the other way (``aria-sort``); a
   row, pressed or reached by the keyboard and Enter, goes to its body as the search does
   (``go``: its layer shown, its details opened, the view framing it). The table is drawn as
   Blueprint's HTML table, compact and interactive, and each heading's tooltip says what its
   column holds (SceneToolbar). */
const SceneBodyList = (() => {
    const say = SceneI18n.t, format = SceneI18n.format;
    type Row = {key: string; deposit: SceneDeposit};
    type Column = {name: string; title: string; tip: string; numeric: boolean;
        /** What a row says in the column, and what it is sorted by. */
        text: (deposit: SceneDeposit) => string; value: (deposit: SceneDeposit) => number | string;
        /** Whether a first press sorts the largest first. */
        largest: boolean};
    const factor = (d: SceneDeposit) => d.leading?.support_ratio_vs_barren ?? -Infinity;
    const COLUMNS: Column[] = [
        {name: "rank", title: "Rank", tip: "Its rank in its area, by its leading deposit model's weighted support ratio against barren ground", numeric: true, text: d => String(d.rank), value: d => d.rank, largest: false},
        {name: "body", title: "Body", tip: "The body's id in the body inventory", numeric: false, text: d => d.body, value: d => d.body, largest: false},
        {name: "model", title: "Leading model", tip: "Its leading deposit model", numeric: false, text: d => SceneInspection.shortName(d), value: d => SceneInspection.shortName(d), largest: false},
        {name: "factor", title: "Support ratio", tip: "The leading deposit model's weighted support ratio against barren ground", numeric: true,
            text: d => d.leading ? d.leading.factor_text || SceneInspection.number(d.leading.support_ratio_vs_barren, 1) : "–", value: factor, largest: true},
        {name: "barren", title: "Barren weight", tip: "Barren ground's relative weight among the models scored", numeric: true,
            text: d => SceneInspection.percentOf(d.barren_weight), value: d => d.barren_weight ?? Infinity, largest: false},
        {name: "top", title: "Top depth", tip: "Its recorded depth to top below the ground", numeric: true, text: d => SceneInspection.number(d.depth_from_m, 0, "m"), value: d => d.depth_from_m ?? Infinity, largest: false},
        {name: "volume", title: "Volume", tip: "Its volume, counted on its model cells", numeric: true, text: d => SceneInspection.number(d.volume_m3, 0, "m³"), value: d => d.volume_m3 ?? -Infinity, largest: true},
    ];
    type Options = {
        host: HTMLElement;
        scene: SceneDocument;
        /** Goes to a body by its key (``body:<i>``) as the search does. */
        go: (key: string) => void;
    };
    function install(options: Options) {
        const {host, scene} = options;
        const rows: Row[] = [];
        scene.bodies.forEach((body, i) => { if (body.deposit) rows.push({key: `body:${i}`, deposit: body.deposit}); });
        // The areas in the scene's order, then any a body names that the scene lists no frame
        // for, then the bodies outside every area.
        const named = (scene.focus_areas || []).map(area => area.name);
        for (const {deposit} of rows) if (deposit.area && !named.includes(deposit.area)) named.push(deposit.area);
        const groups: {area: string | null; members: Row[]}[] = [...named.map(area => ({area, members: rows.filter(row => row.deposit.area === area)})),
            {area: null, members: rows.filter(row => !row.deposit.area)}].filter(group => group.members.length > 0);
        let sorted = COLUMNS[0], descending = false;
        function order(members: Row[]) {
            const by = (row: Row) => sorted.value(row.deposit);
            return members.slice().sort((a, b) => {
                const x = by(a), y = by(b), compared = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
                return (descending ? -compared : compared) || a.deposit.rank - b.deposit.rank;
            });
        }
        function render() {
            if (!rows.length) { host.replaceChildren(); return; }
            const note = document.createElement("p"), table = document.createElement("table"), thead = document.createElement("thead"), head = document.createElement("tr");
            note.className = "note";
            note.textContent = say("The deposit-hypothesis bodies as their run ranked them: within each detail area a body's footprint overlaps most, and the bodies that overlap none together, by the leading deposit model's weighted support ratio against barren ground. Bodies of equal ratio share a rank, and the next rank skips as many; a body's label carries the same rank. Their support ratios and weights are exploration results, not a chance of a deposit. A heading sorts the bodies of every area; a row goes to its body.");
            table.className = "ranked";
            for (const column of COLUMNS) {
                const cell = document.createElement("th"), button = document.createElement("button");
                cell.scope = "col"; cell.dataset.column = column.name; if (column.numeric) cell.className = "numeric";
                if (column === sorted) cell.setAttribute("aria-sort", descending ? "descending" : "ascending");
                button.type = "button"; button.textContent = say(column.title); button.dataset.tip = column.tip;
                if (column === sorted) { const icon = document.createElement("scene-icon"); icon.setAttribute("name", descending ? "caret-down" : "caret-up"); button.append(icon); }
                button.addEventListener("click", () => {
                    descending = column === sorted ? !descending : column.largest;
                    sorted = column; render();
                    host.querySelector<HTMLButtonElement>(`th[data-column="${column.name}"] button`)?.focus();
                });
                cell.append(button); head.append(cell);
            }
            thead.append(head); table.append(thead);
            // One table, so the columns line up from area to area, each area a group of rows
            // under a heading of its own.
            for (const {area, members} of groups) {
                const body = document.createElement("tbody"), heading = document.createElement("tr"), name = document.createElement("th");
                heading.className = "area"; name.scope = "colgroup"; name.colSpan = COLUMNS.length;
                name.textContent = `${area ? say(area) : say("Outside the detail areas")} · ${format(members.length === 1 ? "{0} body" : "{0} bodies", members.length)}`;
                heading.append(name); body.append(heading);
                for (const row of order(members)) {
                    const line = document.createElement("tr");
                    line.tabIndex = 0; line.dataset.key = row.key;
                    for (const column of COLUMNS) {
                        const cell = document.createElement("td");
                        cell.textContent = column.text(row.deposit); if (column.numeric) cell.className = "numeric";
                        line.append(cell);
                    }
                    line.addEventListener("click", () => options.go(row.key));
                    line.addEventListener("keydown", event => { if (event.key === "Enter") { event.preventDefault(); options.go(row.key); } });
                    body.append(line);
                }
                table.append(body);
            }
            host.replaceChildren(note, table);
            SceneToolbar.relabel(host);
        }
        render();
        return {
            /** Whether the scene holds any body to list, which the action bar offers the panel by. */
            any: rows.length > 0,
            /** Writes the table again in the reader's language. */
            relabel: render,
        };
    }
    return {install};
})();
