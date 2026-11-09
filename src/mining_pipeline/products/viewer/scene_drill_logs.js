// scene_drill_logs.js is generated from scene_drill_logs.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
const SceneDrillLogs = (() => {
    // Details and the legend are built when shown, so their fixed words are in the page's language then.
    const say = (text) => typeof SceneI18n !== 'undefined' ? SceneI18n.t(text) : text;
    const format = (template, ...values) => typeof SceneI18n !== 'undefined' ? SceneI18n.format(template, ...values) : template.replace(/\{(\d)\}/g, (_, slot) => String(values[+slot] ?? ''));
    const css = (c) => `rgb(${c.map(v => Math.round(v * 255)).join(',')})`;
    const number = (v) => Number(v).toLocaleString('en-US', { maximumSignificantDigits: 5 });
    const subtract = (a, b) => a.map((value, i) => value - b[i]);
    const dot = (a, b) => a.reduce((value, x, i) => value + x * b[i], 0);
    const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    const unit = (a) => { const length = Math.hypot(...a); return length > 1e-12 ? a.map(value => value / length) : null; };
    function tubeGeometry(paths, radius, sides) {
        if (!Number.isFinite(radius) || radius <= 0 || !Number.isInteger(sides) || sides < 3)
            throw Error('Invalid drill tube display dimensions');
        const positions = [], normals = [], indices = [];
        for (const path of paths) {
            const points = [];
            for (const point of path) {
                if (!Array.isArray(point) || point.length !== 3 || !point.every(Number.isFinite))
                    throw Error('Drill tube requires finite XYZ coordinates');
                if (!points.length || Math.hypot(...subtract(point, points.at(-1))) > 1e-12)
                    points.push(point);
            }
            if (points.length < 2)
                continue;
            // Consecutive points are at least 1e-12 apart, so every segment has a direction.
            const segments = points.slice(1).map((point, i) => unit(subtract(point, points[i])));
            const tangents = points.map((_point, i) => i === 0 ? segments[0] : i === points.length - 1 ? segments.at(-1) : unit(segments[i - 1].map((v, k) => v + segments[i][k])) || segments[i]);
            const start = positions.length / 3;
            let previous = null;
            points.forEach((point, i) => {
                const tangent = tangents[i];
                let normal = previous && unit(previous.map((v, k) => v - dot(previous, tangent) * tangent[k]));
                if (!normal) {
                    const axis = [0, 1, 2].reduce((best, k) => Math.abs(tangent[k]) < Math.abs(tangent[best]) ? k : best, 0);
                    normal = unit(cross(tangent, [0, 1, 2].map(k => k === axis ? 1 : 0)));
                }
                const binormal = cross(tangent, normal);
                previous = normal;
                for (let side = 0; side < sides; side++) {
                    const theta = 2 * Math.PI * side / sides, n = normal.map((v, k) => v * Math.cos(theta) + binormal[k] * Math.sin(theta));
                    positions.push(...point.map((value, k) => value + radius * n[k]));
                    normals.push(...n);
                    if (i) {
                        const a = start + (i - 1) * sides + side, b = start + (i - 1) * sides + (side + 1) % sides, c = start + i * sides + side, d = start + i * sides + (side + 1) % sides;
                        indices.push(a, b, c, b, d, c);
                    }
                }
            });
            // Separate cap vertices keep their flat normals out of the smooth side wall.
            for (const end of [0, points.length - 1]) {
                const centre = positions.length / 3, normal = tangents[end].map(v => end === 0 ? -v : v);
                positions.push(...points[end]);
                normals.push(...normal);
                for (let side = 0; side < sides; side++) {
                    positions.push(...positions.slice((start + end * sides + side) * 3, (start + end * sides + side + 1) * 3));
                    normals.push(...normal);
                }
                for (let side = 0; side < sides; side++) {
                    const a = centre + 1 + side, b = centre + 1 + (side + 1) % sides;
                    indices.push(...(end === 0 ? [centre, b, a] : [centre, a, b]));
                }
            }
        }
        return { positions, normals, indices };
    }
    function pointGeometry(point, radius, thetaResolution, phiResolution) {
        if (!Array.isArray(point) || point.length !== 3 || !point.every(Number.isFinite) || !Number.isFinite(radius) || radius <= 0 || !Number.isInteger(thetaResolution) || thetaResolution < 3 || !Number.isInteger(phiResolution) || phiResolution < 3)
            throw Error('Invalid drill point display dimensions');
        const positions = [], normals = [], indices = [];
        for (let row = 0; row <= phiResolution; row++) {
            const phi = Math.PI * row / phiResolution;
            for (let column = 0; column < thetaResolution; column++) {
                const theta = 2 * Math.PI * column / thetaResolution, n = [Math.sin(phi) * Math.cos(theta), Math.sin(phi) * Math.sin(theta), Math.cos(phi)];
                positions.push(...point.map((v, k) => v + radius * n[k]));
                normals.push(...n);
                if (row) {
                    const a = (row - 1) * thetaResolution + column, b = (row - 1) * thetaResolution + (column + 1) % thetaResolution, c = row * thetaResolution + column, d = row * thetaResolution + (column + 1) % thetaResolution;
                    indices.push(a, c, b, b, c, d);
                }
            }
        }
        return { positions, normals, indices };
    }
    function category(channel, value, style) {
        const categories = channel.categories || [], index = Math.max(0, categories.indexOf(value));
        const palette = categories.length > 10 ? style.categorical_palette_wide : style.categorical_palette;
        return palette[index % palette.length];
    }
    function scale(channel) {
        return channel.unit === '%' ? [0, 100] : [channel.minimum, channel.maximum];
    }
    function colour(channel, span, style) {
        if (span.status === 'conflict' || span.status === 'repeat')
            return style.conflict_color;
        if (span.status === 'qualified')
            return style.qualified_color;
        if (span.status !== 'value')
            return style.missing_color;
        if (channel.type === 'categorical')
            return category(channel, span.value, style);
        const [minimum, maximum] = scale(channel), range = maximum - minimum;
        if (!range)
            return style.actual_color;
        const palette = channel.support === 'point' ? style.point_palette : style.numeric_palette;
        const index = Math.min(palette.length - 1, Math.max(0, Math.floor((span.value - minimum) / range * palette.length)));
        return palette[index];
    }
    function pieces(span, hole) {
        return Array.isArray(span.points) && span.points.length >= 2 ? [{ h: hole, path: span.points }] : [];
    }
    function drillBasis(hole) {
        return [['path_basis', 'Display trajectory'], ['position_basis', 'Position basis'],
            ['elevation_basis', 'Elevation basis'], ['survey_record', 'Survey / trajectory source'],
            ['azimuth_reference', 'Display north reference']]
            .filter(([key]) => hole[key] != null && hole[key] !== '').map(([key, label]) => [label, String(hole[key])]);
    }
    function details(hole, channel, span) {
        const status = { conflict: 'Overlapping results', qualified: 'Qualified result', missing: 'No recorded value' };
        // A categorical value may be one the pipeline writes (present, not logged), which the
        // dictionary holds; a class the log records stays as it is.
        const shown = channel.type === 'categorical' ? say(String(span.value)) : `${span.value}${channel.unit ? ' ' + channel.unit : ''}`;
        const rows = [['Depth along hole', `${number(span.from_m)}–${number(span.to_m)} m`],
            [channel.label, span.status === 'value' ? shown : status[span.status] && say(status[span.status])],
            ...drillBasis(hole)];
        if (!pieces(span, hole).length)
            rows.push(['Spatial support', say('Unlocated — no display geometry')]);
        const records = span.records.map(r => ({ ...r, depth: `${number(r.from_m)}–${number(r.to_m)} m`, result: `${r.qualifier || (r.value ?? say('Unknown'))}${channel.unit ? ' ' + channel.unit : ''}` }));
        return { title: hole.id, subtitle: channel.label, rows, links: span.records.filter(r => r.photo).map(r => ({ label: 'Core photograph', url: r.photo })), sections: [{ title: 'Source intervals', open: true, table: { columns: [['sample_id', 'Sample'], ['depth', 'Depth'], ['result', 'Result'], ['method', 'Method'], ['source', 'Source'], ['notes', 'Notes']], records } }] };
    }
    function pointDetails(hole, channel, point) {
        const rows = [['Support', say('Point observation; no interval grade or true width')],
            ['Depth along hole', point.depth_m == null ? say('Unknown') : `${number(point.depth_m)} m`],
            ['Units', channel.unit || say('Unknown — no conversion applied')], ['Instrument', channel.instrument || say('Unrecorded')],
            ['Observations', String(point.records.length)], ...drillBasis(hole)];
        if (channel.unit_basis)
            rows.push(['Unit authority', channel.unit_basis]);
        const unknown = say('Unknown');
        const records = point.records.map(r => ({ ...r, depth: r.depth_m == null ? unknown : `${number(r.depth_m)} m`,
            result: r.raw_value || r.qualifier || (r.value ?? unknown), error_units: r.error_unit || unknown, lod_units: r.lod_unit || unknown }));
        return { title: hole.id, subtitle: channel.label + ' · point observations', rows,
            links: point.records.filter(r => r.photo).map(r => ({ label: 'Core photograph', url: r.photo })),
            sections: [{ title: 'Original point observations — repeats kept separately', open: true, table: {
                        columns: [['sample_id', 'Sample / reading'], ['depth', 'Depth'], ['result', 'Source result'], ['raw_value', 'Raw value'], ['qualifier', 'Qualifier'], ['reported_error', 'Provider error (not full analytical uncertainty)'], ['error_units', 'Error units'], ['lod', 'LOD / screening bound (see source notes)'], ['lod_units', 'LOD / bound units'], ['reported_unit', 'Source unit statement'], ['method', 'Method'], ['source', 'Source'], ['source_locator', 'Source locator'], ['source_sha256', 'Source SHA256'], ['depth_basis', 'Depth authority'], ['notes', 'Notes']], records
                    } }] };
    }
    // The logs of a hole that shown() hides are left out of the meshes drawn. Their picks stay,
    // each naming its hole, so the inspector leaves them out as it leaves out the hole.
    function create(data, scene, holeMesh, gl, pointMesh = null, style, shown = () => true) {
        const available = (key) => data.tracks.some(t => t.channel === key) || (data.point_tracks || []).some(t => t.channel === key);
        let active = data.channels.find(c => c.key === scene.drill_log_channel && available(c.key))?.key || data.channels.find(c => c.label === 'Cu (copper)' && available(c.key))?.key || data.channels.find(c => available(c.key))?.key || '', meshes = [], picks = [];
        const dispose = (mesh) => { if (mesh)
            for (const k of ['vb', 'nb', 'ib'])
                if (mesh[k])
                    gl.deleteBuffer(mesh[k]); };
        function select(key) {
            meshes.forEach(dispose);
            picks.forEach(p => dispose(p.mesh));
            meshes = [];
            picks = [];
            active = key;
            const channel = data.channels.find(c => c.key === key);
            if (!channel)
                return;
            const groups = new Map();
            for (const track of data.tracks.filter(t => t.channel === key))
                for (const span of track.spans) {
                    const hole = scene.drillholes[track.hole_index], c = colour(channel, span, style), segments = pieces(span, hole), k = c.join(',');
                    if (segments.length && shown(track.hole_index)) {
                        if (!groups.has(k))
                            groups.set(k, { colour: c, segments: [] });
                        groups.get(k).segments.push(...segments);
                    }
                    picks.push({ key: `interval:${picks.length}`, hole: track.hole_index, mesh: segments.length ? holeMesh(segments, c, style.interval_radius_m) : null,
                        unlocated_label: segments.length ? '' : `${hole.id} · ${number(span.from_m)}–${number(span.to_m)} m · ${span.records.length} source record(s)`,
                        details: () => details(hole, channel, span) });
                }
            // Bound each index buffer below WebGL 1's 16-bit vertex limit.
            for (const group of groups.values()) {
                let batch = [], vertices = 0;
                for (const segment of group.segments) {
                    const count = (segment.path.length + 2) * style.tube_sides + 2;
                    if (batch.length && vertices + count > 65000) {
                        meshes.push(holeMesh(batch, group.colour, style.interval_radius_m));
                        batch = [];
                        vertices = 0;
                    }
                    batch.push(segment);
                    vertices += count;
                }
                if (batch.length)
                    meshes.push(holeMesh(batch, group.colour, style.interval_radius_m));
            }
            for (const track of (data.point_tracks || []).filter(t => t.channel === key))
                for (const point of track.points) {
                    if (!point.point || !pointMesh)
                        continue;
                    const hole = scene.drillholes[track.hole_index], mesh = pointMesh(point.point, colour(channel, point, style));
                    if (shown(track.hole_index))
                        meshes.push(mesh);
                    picks.push({ key: `point:${picks.length}`, hole: track.hole_index, mesh, details: () => pointDetails(hole, channel, point) });
                }
        }
        select(active);
        function controls(parent, changed) {
            for (const item of scene.drill_documents || []) {
                const url = SceneInspection.safeLink(item.url);
                if (!url)
                    continue;
                const link = document.createElement('a');
                link.href = url;
                link.target = '_blank';
                link.rel = 'noopener';
                link.style.cssText = 'color:#78c7ed;display:block;margin:8px 0';
                link.textContent = say(item.label);
                parent.append(link);
            }
            if (!data.channels.length)
                return;
            const label = document.createElement('label');
            label.textContent = say('Drillhole log channel');
            const selector = document.createElement('select');
            selector.id = 'drill-log-channel';
            selector.style.cssText = 'width:100%;background:#1c2630;color:inherit;padding:5px';
            for (const c of [{ key: '', label: say('Hole status') }, ...data.channels]) {
                const option = document.createElement('option');
                option.value = c.key;
                option.textContent = say(SceneInspection.value(c.label)) + (c.unit ? ' (' + c.unit + ')' : '');
                selector.append(option);
            }
            selector.value = active;
            label.append(selector);
            parent.append(label);
            const legend = document.createElement('div');
            legend.id = 'drill-log-legend';
            legend.style.cssText = 'font-size:11px;margin:6px 0;line-height:1.4';
            parent.append(legend);
            const swatch = (c, text, container = legend) => { const row = document.createElement('div'), sw = document.createElement('span'); sw.className = 'sw'; sw.style.background = css(c); row.append(sw, document.createTextNode(SceneInspection.value(text))); container.append(row); };
            function update() {
                legend.replaceChildren();
                const c = data.channels.find(c => c.key === active);
                if (c?.type === 'numeric' && c.minimum != null) {
                    const [minimum, maximum] = scale(c), palette = c.support === 'point' ? style.point_palette : style.numeric_palette;
                    const bar = document.createElement('div');
                    bar.style.cssText = 'height:12px;background:' + (minimum === maximum ? css(style.actual_color) : 'linear-gradient(to right,' + palette.map(css).join(',') + ')');
                    legend.append(bar);
                    const unit = c.unit || say('(units unknown)');
                    const range = document.createElement('div');
                    range.textContent = minimum === maximum ? `${number(minimum)} ${unit} · ${say('constant recorded value')}` : `${format('{0} to {1} {2}', number(minimum), number(maximum), unit)} · ${say('linear scale')}`;
                    legend.append(range);
                }
                if (c?.type === 'categorical') {
                    const box = document.createElement('details'), summary = document.createElement('summary');
                    summary.textContent = `${c.categories.length} ${say('recorded descriptions / categories')}`;
                    box.append(summary);
                    const list = document.createElement('div');
                    list.style.cssText = 'max-height:220px;overflow:auto';
                    box.append(list);
                    c.categories.forEach(v => swatch(category(c, v, style), say(String(v)), list));
                    legend.append(box);
                }
                swatch(c ? style.missing_color : style.actual_color, say(c ? 'No value recorded / gap' : 'Actual / historical hole'));
                swatch(style.planned_color, say('Planned hole'));
                if (c && data.tracks.some(t => t.channel === active && t.spans.some(s => s.status === 'conflict')))
                    swatch(style.conflict_color, say('Overlapping results — click for records'));
                if (c && data.tracks.some(t => t.channel === active && t.spans.some(s => s.status === 'qualified')))
                    swatch(style.qualified_color, say('Qualified result — click for qualifier'));
                const geometryNote = document.createElement('div');
                geometryNote.textContent = say('Tube width is a display symbol, not the physical borehole diameter.');
                legend.append(geometryNote);
                const unlocated = picks.filter(p => p.unlocated_label);
                if (unlocated.length) {
                    const box = document.createElement('details'), summary = document.createElement('summary');
                    summary.textContent = format('{0} unlocated source intervals', unlocated.length);
                    box.append(summary);
                    const list = document.createElement('div');
                    list.style.cssText = 'max-height:220px;overflow:auto';
                    for (const pick of unlocated) {
                        const button = document.createElement('button');
                        button.type = 'button';
                        button.dataset.inspect = pick.key;
                        button.textContent = say(pick.unlocated_label);
                        button.style.cssText = 'display:block;margin:5px 0';
                        list.append(button);
                    }
                    box.append(list);
                    legend.append(box);
                }
                if (c?.support === 'point') {
                    const note = document.createElement('div');
                    note.textContent = `${say('Point observations only; marker size is a display symbol, not sample length.')} ${c.unit ? format('Native {0} scale.', c.unit) : say('Units unknown; no conversion applied.')}`;
                    legend.append(note);
                    const points = (data.point_tracks || []).filter(t => t.channel === active).flatMap(t => t.points);
                    if (points.some(p => p.status === 'repeat'))
                        swatch(style.conflict_color, say('Repeated point observations — click for every original record'));
                    if (points.some(p => p.status === 'qualified'))
                        swatch(style.qualified_color, say('Censored / qualified point — click for raw value'));
                    const missing = points.filter(p => !p.point);
                    if (missing.length) {
                        const box = document.createElement('details'), summary = document.createElement('summary');
                        summary.textContent = format('{0} unlocated source observations', missing.reduce((n, p) => n + p.records.length, 0));
                        box.append(summary);
                        const table = document.createElement('table'), head = document.createElement('tr');
                        table.style.cssText = 'font-size:11px;white-space:nowrap';
                        const columns = pointDetails({}, c, missing[0]).sections[0].table.columns;
                        for (const [, label] of columns) {
                            const cell = document.createElement('th');
                            cell.textContent = say(label);
                            head.append(cell);
                        }
                        table.append(head);
                        for (const p of missing)
                            for (const r of pointDetails({}, c, p).sections[0].table.records) {
                                const row = document.createElement('tr');
                                for (const [field] of columns) {
                                    const cell = document.createElement('td');
                                    cell.textContent = (r[field] ?? say('Unknown'));
                                    row.append(cell);
                                }
                                table.append(row);
                            }
                        const scroll = document.createElement('div');
                        scroll.style.cssText = 'overflow:auto;max-height:250px';
                        scroll.append(table);
                        box.append(scroll);
                        legend.append(box);
                    }
                }
            }
            selector.addEventListener('change', () => { select(selector.value); update(); changed(); });
            update();
        }
        return { get active() { return active; }, get meshes() { return meshes; }, get picks() { return picks; }, controls, refresh: () => select(active) };
    }
    return { create, colour, scale, details, pointDetails, pieces, tubeGeometry, pointGeometry };
})();
