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
    const escape = (value) => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    /* Where the vertex shaders put a drill symbol, in displayed metres (z exaggerated), so the page
       and its picking agree. ``drill`` 1 is a tube: its side vertices (uv.x 1) move out along their
       normals until it is at least drillSize.y pixels wide, so a trace stays visible far off, and
       vf is how squarely it faces the eye, which the rim darkens by. ``drill`` 2 is a core pXRF
       track: a ribbon square to the eye beside the trace, uv.x across it in track widths and uv.y
       the depth along the hole; nrm holds the hole's direction. Tracks keep the same order left to
       right on screen from any side, and a track is drillSize.z metres wide, or drillSize.w
       pixels where that is wider. ``drill`` 3 is an outline laid on the ground (a trench's
       rim), nrm its segment's across direction and uv (side, end) each vertex's side of it
       (-1 or 1) and end of it (-1 at its start, 1 at its end): each segment grows across and
       along until it is drillSize.y pixels across, so far off even a rim smaller than a pixel
       shows as a mark of that size, and is lifted by drillSize.z pixels' worth of metres, so it
       stays above the coarser ground the page draws; close up it lies on the ground. */
    const GLSL = `uniform int drill;uniform vec3 eye;uniform vec3 right;uniform float pxm;uniform vec4 drillSize;varying float vf;varying float vh;
vec3 drillPlace(vec3 q,vec3 n,vec2 s,float ve){vf=1.0;vh=0.0;if(drill==0)return q;
float metre=max(length(eye-q),1e-6)*pxm;float r=max(drillSize.x,0.5*drillSize.y*metre);
if(drill==1){vec3 m=normalize(vec3(n.x,n.y,n.z/ve));vec3 p=q+m*(r-drillSize.x)*s.x;vf=abs(dot(m,normalize(eye-p)));return p;}
if(drill==3){vec3 m=normalize(vec3(n.x,n.y,0.0));vec3 p=q+(m*s.x+vec3(m.y,-m.x,0.0)*s.y)*(r-drillSize.x);p.z+=drillSize.z*metre;return p;}
vec3 t=normalize(vec3(n.x,n.y,n.z*ve));vec3 side=cross(t,normalize(eye-q));float l=length(side);side=l>1e-6?side/l:right;if(dot(side,right)<0.0)side=-side;
float w=max(drillSize.z,drillSize.w*metre);vh=s.y/w+s.x;return q+side*(r+0.4*w+s.x*w);}`;
    function drillLocations(gl, program) {
        return { mode: gl.getUniformLocation(program, 'drill'), eye: gl.getUniformLocation(program, 'eye'), right: gl.getUniformLocation(program, 'right'),
            pxm: gl.getUniformLocation(program, 'pxm'), size: gl.getUniformLocation(program, 'drillSize') };
    }
    function applyView(gl, at, view) {
        gl.uniform1i(at.mode, 0);
        gl.uniform3fv(at.eye, view?.eye || [0, 0, 1]);
        gl.uniform3fv(at.right, view?.right || [1, 0, 0]);
        gl.uniform1f(at.pxm, view?.pxm || 0);
    }
    // ``mesh.drill`` sets how the vertex shader places it; the trace's and the tracks' sizes come
    // from the style.
    function applyMesh(gl, at, mesh, style) {
        const mode = mesh.drill || 0;
        gl.uniform1i(at.mode, style ? mode : 0);
        if (!style || !mode)
            return;
        if (mode === 3) {
            gl.uniform4f(at.size, mesh.radius ?? 0, mesh.minimum_px ?? 0, mesh.lift_px ?? 0, 0);
            return;
        }
        gl.uniform4f(at.size, mode === 1 ? mesh.radius ?? style.radius_m : style.radius_m, mode === 1 ? mesh.minimum_px ?? style.trace_minimum_px : style.trace_minimum_px, style.track_width_m, style.track_minimum_px);
    }
    // The CPU twin of drillPlace for a track, in displayed metres: where a track label stands.
    function trackPlace(q, direction, across, view, style) {
        const metre = Math.max(Math.hypot(...subtract(view.eye, q)), 1e-6) * view.pxm;
        const r = Math.max(style.radius_m, 0.5 * style.trace_minimum_px * metre), w = Math.max(style.track_width_m, style.track_minimum_px * metre);
        const t = unit([direction[0], direction[1], direction[2] * view.vexag]) || [0, 0, -1];
        let side = unit(cross(t, unit(subtract(view.eye, q)) || [0, 0, 1])) || view.right.slice();
        if (dot(side, view.right) < 0)
            side = side.map(v => -v);
        return q.map((v, k) => v + side[k] * (r + 0.4 * w + across * w));
    }
    /* A track's ribbon along ``path`` from ``fromM`` down the hole: two vertices at every point,
       ``across`` its two edges in track widths. Positions are the trace itself; the shader moves
       them beside it. Normals carry the hole's direction and uvs (across, depth along the hole). */
    function ribbonGeometry(path, fromM, across) {
        const points = [];
        for (const point of path) {
            if (!Array.isArray(point) || point.length !== 3 || !point.every(Number.isFinite))
                throw Error('Drill track requires finite XYZ coordinates');
            if (!points.length || Math.hypot(...subtract(point, points.at(-1))) > 1e-12)
                points.push(point);
        }
        const positions = [], normals = [], uvs = [], indices = [];
        if (points.length < 2)
            return { positions, normals, indices, uvs };
        const segments = points.slice(1).map((point, i) => unit(subtract(point, points[i])));
        let depth = fromM;
        points.forEach((point, i) => {
            const tangent = i === 0 ? segments[0] : i === points.length - 1 ? segments.at(-1) : unit(segments[i - 1].map((v, k) => v + segments[i][k])) || segments[i];
            if (i)
                depth += Math.hypot(...subtract(point, points[i - 1]));
            for (const edge of across) {
                positions.push(...point);
                normals.push(...tangent);
                uvs.push(edge, depth);
            }
            if (i) {
                const a = 2 * (i - 1);
                indices.push(a, a + 1, a + 2, a + 1, a + 3, a + 2);
            }
        });
        return { positions, normals, indices, uvs };
    }
    function tubeGeometry(paths, radius, sides) {
        if (!Number.isFinite(radius) || radius <= 0 || !Number.isInteger(sides) || sides < 3)
            throw Error('Invalid drill tube display dimensions');
        const positions = [], normals = [], indices = [], uvs = [];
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
                    uvs.push(1, 0);
                    if (i) {
                        const a = start + (i - 1) * sides + side, b = start + (i - 1) * sides + (side + 1) % sides, c = start + i * sides + side, d = start + i * sides + (side + 1) % sides;
                        indices.push(a, b, c, b, d, c);
                    }
                }
            });
            // Separate cap vertices keep their flat normals out of the smooth side wall.
            for (const end of [0, points.length - 1]) {
                const centre = positions.length / 3, normal = tangents[end].map(v => end === 0 ? -v : v);
                // Cap vertices (uv.x 0) do not widen, so a widened trace does not grow past its ends.
                positions.push(...points[end]);
                normals.push(...normal);
                uvs.push(0, 0);
                for (let side = 0; side < sides; side++) {
                    positions.push(...positions.slice((start + end * sides + side) * 3, (start + end * sides + side + 1) * 3));
                    normals.push(...normal);
                    uvs.push(0, 0);
                }
                for (let side = 0; side < sides; side++) {
                    const a = centre + 1 + side, b = centre + 1 + (side + 1) % sides;
                    indices.push(...(end === 0 ? [centre, b, a] : [centre, a, b]));
                }
            }
        }
        return { positions, normals, indices, uvs };
    }
    // A path's length along it to each of its points.
    function chainage(path) {
        const along = [0];
        for (let i = 1; i < path.length; i++)
            along.push(along[i - 1] + Math.hypot(...subtract(path[i], path[i - 1])));
        return along;
    }
    // The stretch of ``path`` from ``fromM`` to ``toM`` along it (its depth along the hole, for a
    // hole's path), its ends interpolated; null where the stretch has no length on the path.
    function along(path, fromM, toM) {
        const at = chainage(path), total = at.at(-1), start = Math.max(0, fromM), end = Math.min(total, toM);
        if (!(end > start))
            return null;
        const point = (d) => { let i = 1; while (i < path.length - 1 && at[i] < d)
            i++; const span = at[i] - at[i - 1], t = span > 0 ? (d - at[i - 1]) / span : 0; return path[i - 1].map((v, k) => v + (path[i][k] - v) * t); };
        return [point(start), ...path.filter((_, i) => at[i] > start && at[i] < end), point(end)];
    }
    // A path cut into dashes ``dash`` metres long with ``gap`` metres between them, from its start.
    function dashes(path, dash, gap) {
        const total = chainage(path).at(-1), out = [];
        if (!(dash > 0) || !(total > 0))
            return out;
        for (let start = 0; start < total; start += dash + Math.max(0, gap)) {
            const piece = along(path, start, Math.min(total, start + dash));
            if (piece)
                out.push(piece);
        }
        return out;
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
        const palette = channel.support === 'point' ? style.point_palette : style.numeric_palette;
        if (!range)
            return constant(palette);
        const index = Math.min(palette.length - 1, Math.max(0, Math.floor((span.value - minimum) / range * palette.length)));
        return palette[index];
    }
    // One recorded value has no range to stretch over: the middle of its palette, never the
    // trace's own colour.
    function constant(palette) { return palette[Math.floor(palette.length / 2)]; }
    // A core pXRF track's interval: its class's colour on the reference scale; grey where readings
    // below detection leave its class open; grey under hatching where only an unconverted
    // instrument read it.
    function trackColour(span, scales, style) {
        if (span.status === 'value' && span.class_index != null)
            return scales.classes[span.class_index].colour;
        return span.status === 'below_detection' ? style.qualified_color : style.missing_color;
    }
    function grouped(value) { return value.toLocaleString('en-US', { maximumSignificantDigits: 6 }); }
    // What a class of an element's scale spans, in the scale's unit.
    function classRange(breaks, index) {
        if (index <= 0)
            return `< ${grouped(breaks[0])}`;
        if (index >= breaks.length)
            return `≥ ${grouped(breaks.at(-1))}`;
        return `${grouped(breaks[index - 1])}–${grouped(breaks[index])}`;
    }
    function trackDetails(hole, track, span, scales) {
        const element = scales.elements.find(item => item.element === track.element), unit = track.unit;
        const className = (index) => `${say(scales.classes[index].label)} (${element ? classRange(element.breaks, index) : '?'} ${unit})`;
        // A composite's value counts its readings below detection as nothing, so where it has
        // any its truth lies between that value and the value plus their limits.
        const ranged = (value, censored, bound) => censored > 0
            ? format('{0} to {1} {2} ({3}% below detection)', number(value), bound == null ? say('open') : number(value + bound), unit, Math.round(100 * censored))
            : `${number(value)} ${unit}`;
        const value = span.status === 'not_converted' ? say('Not on the reference scale') : ranged(span.value_ppm, span.censored_share, span.censored_bound_ppm);
        const converted = span.status === 'not_converted' ? say('No: the database did not convert this instrument for this element and hole')
            : span.converted_share > 0 ? format('Yes: {0}% of it converted from {1}', Math.round(100 * span.converted_share), span.converted_from.join(', ') || say('another instrument'))
                : say('No: read by the reference instrument');
        const rows = [['Element', track.element], ['Depth along hole', `${number(span.from_m)}–${number(span.to_m)} m`],
            ['Value', value],
            ['Class', span.status === 'value' ? className(span.class_index) : say(span.status === 'below_detection' ? 'Not known: readings below detection leave it open' : 'None: not on the reference scale')],
            ['Scale', format('{0} scale', track.reference)], ['Instrument', span.instrument], ['Converted', converted],
            ['Coverage', format('{0}% of the interval read', Math.round(100 * span.coverage))], ...drillBasis(hole)];
        const sections = [];
        if (span.readings.length)
            sections.push({ title: 'Readings not on the reference scale', open: true, table: {
                    columns: [['instrument', 'Instrument'], ['value', 'Value as read'], ['below', 'Below detection'], ['reason', 'Why not converted']],
                    records: span.readings.map(r => ({ instrument: r.instrument, value: ranged(r.value_ppm, r.censored_share, r.censored_bound_ppm), below: `${Math.round(100 * r.censored_share)}%`, reason: r.reason }))
                } });
        if (element)
            sections.push({ title: 'Fixed scale', table: { columns: [['label', 'Class'], ['range', 'Range']],
                    records: scales.classes.map((c, i) => ({ label: say(c.label), range: `${classRange(element.breaks, i)} ${unit}` })) }, rows: [['Basis', element.basis]] });
        return { title: hole.id, subtitle: format('{0}, core pXRF', track.element), rows, sections };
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
    // A view with core pXRF tracks opens on them beside bare traces; the log channels wait in
    // their list.
    function create(data, scene, holeMesh, gl, pointMesh = null, style, shown = () => true, ribbonMesh = null) {
        const available = (key) => data.tracks.some(t => t.channel === key) || (data.point_tracks || []).some(t => t.channel === key);
        const scales = data.element_scales || null, elementTracks = data.element_tracks || [];
        // The legend's drilled holes, each campaign in its colour: the current drilling's, and the
        // historical campaigns' (kind 'historical', or none recorded, as the page reads a hole).
        const campaigns = new Set((scene.drillholes || []).filter(h => h.kind !== 'proposed').map(h => !h.kind || h.kind === 'historical' ? 'historical' : 'current'));
        const holeKey = () => [...(campaigns.has('current') ? [{ colour: style.actual_color, text: say('Current drill hole') }] : []),
            ...(campaigns.has('historical') ? [{ colour: style.historical_color, text: say('Historical drill hole') }] : [])];
        const order = scales ? scales.elements.map(item => item.element).filter(element => elementTracks.some(t => t.element === element)) : [];
        const maximum = scales?.maximum_tracks || 4;
        let active = data.channels.find(c => c.key === scene.drill_log_channel && available(c.key))?.key || (order.length ? '' : data.channels.find(c => c.label === 'Cu (copper)' && available(c.key))?.key || data.channels.find(c => available(c.key))?.key || ''), meshes = [], picks = [];
        let ticked = scales ? scales.opening.filter(element => order.includes(element)) : [], trackMeshes = [], trackPicks = [];
        const dispose = (mesh) => { if (mesh)
            for (const k of ['vb', 'nb', 'ib', 'uvb'])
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
        // Each ticked element is a track beside every hole that has it, in the scale's order of
        // elements whatever order they were ticked in, so a track sits in the same place on
        // every hole. One mesh per colour draws them; each interval keeps a mesh of its own to
        // be picked by.
        function selectTracks(list) {
            trackMeshes.forEach(dispose);
            trackPicks.forEach(p => dispose(p.mesh));
            trackMeshes = [];
            trackPicks = [];
            ticked = order.filter(element => list.includes(element)).slice(0, maximum);
            if (!scales || !ribbonMesh)
                return;
            const groups = new Map();
            for (const track of elementTracks) {
                const position = ticked.indexOf(track.element);
                if (position < 0)
                    continue;
                const hole = scene.drillholes[track.hole_index];
                for (const span of track.spans) {
                    const geometry = ribbonGeometry(span.points, span.from_m, [position + 0.06, position + 0.94]);
                    if (!geometry.indices.length)
                        continue;
                    const c = trackColour(span, scales, style), hatch = span.status === 'not_converted', k = c.join(',') + (hatch ? ':hatch' : '');
                    if (shown(track.hole_index)) {
                        if (!groups.has(k))
                            groups.set(k, { colour: c, hatch, geometries: [] });
                        groups.get(k).geometries.push(geometry);
                    }
                    trackPicks.push({ key: `track:${trackPicks.length}`, hole: track.hole_index, mesh: ribbonMesh(geometry, c, hatch), details: () => trackDetails(hole, track, span, scales) });
                }
            }
            for (const group of groups.values()) {
                let batch = [], vertices = 0;
                for (const geometry of group.geometries) {
                    const count = geometry.positions.length / 3;
                    if (batch.length && vertices + count > 65000) {
                        trackMeshes.push(ribbonMesh(merge(batch), group.colour, group.hatch));
                        batch = [];
                        vertices = 0;
                    }
                    batch.push(geometry);
                    vertices += count;
                }
                if (batch.length)
                    trackMeshes.push(ribbonMesh(merge(batch), group.colour, group.hatch));
            }
        }
        selectTracks(ticked);
        // Where each shown hole's tracks are named: above its collar, over each track.
        function trackLabels(view, origin) {
            const labels = [];
            const holesWith = new Map();
            for (const track of elementTracks)
                if (ticked.includes(track.element) && shown(track.hole_index))
                    holesWith.set(track.hole_index, (holesWith.get(track.hole_index) || new Set()).add(track.element));
            for (const [index, elements] of holesWith) {
                const path = data.paths[String(index)];
                if (!path || path.length < 2)
                    continue;
                const displayed = (p) => [p[0] - origin[0], p[1] - origin[1], (p[2] - origin[2]) * view.vexag];
                const collar = displayed(path[0]), direction = subtract(path[1], path[0]);
                ticked.forEach((element, position) => {
                    if (!elements.has(element))
                        return;
                    const q = trackPlace(collar, direction, position + 0.5, view, style);
                    labels.push({ text: element, at: [q[0] + origin[0], q[1] + origin[1], q[2] / view.vexag + origin[2]] });
                });
            }
            return labels;
        }
        // The legend's entries: the drilled holes' colours, and the classes of the elements shown
        // with each element's ranges, unit and scale.
        function legendHTML(holesShown) {
            if (!holesShown)
                return '';
            let html = holeKey().map(item => `<div class="entry"><span class="sw" style="background:${css(item.colour)}"></span>${escape(item.text)}</div>`).join('');
            if (!scales || !ticked.length || !trackMeshes.length)
                return html;
            const elements = ticked.map(element => scales.elements.find(item => item.element === element));
            const hatch = `repeating-linear-gradient(135deg,${css(style.missing_color)} 0 3px,${css(style.hatch_color)} 3px 5px)`;
            html += `<div class="entry" id="pxrf-legend"><b>${escape(say('Core pXRF: fixed element classes'))}</b>`
                + `<div><small>${escape(format('{0} scale', scales.reference || ''))} · ${escape(format('palette {0}', scales.palette))}</small></div>`
                + `<table class="classes"><tr><th></th><th>${escape(say('Class'))}</th>${elements.map(item => `<th>${escape(item.element)} (${escape(scales.unit)})</th>`).join('')}</tr>`
                + scales.classes.map((c, i) => `<tr><td><span class="sw" style="background:${css(c.colour)}"></span></td><td>${escape(say(c.label))}</td>${elements.map(item => `<td>${escape(classRange(item.breaks, i))}</td>`).join('')}</tr>`).join('') + '</table>'
                + `<div><span class="sw" style="background:${css(style.qualified_color)}"></span>${escape(say('Below detection: class not known'))}</div>`
                + `<div><span class="sw" style="background:${hatch}"></span>${escape(say('Not converted to the reference scale: as read, no class'))}</div>`
                + `<div><small>${escape(format('Tracks beside each hole, left to right: {0}', ticked.join(', ')))}</small></div></div>`;
            return html;
        }
        function controls(parent, changed) {
            for (const item of scene.drill_documents || []) {
                const url = SceneInspection.safeLink(item.url);
                if (!url)
                    continue;
                const link = document.createElement('a');
                link.href = url;
                link.target = '_blank';
                link.rel = 'noopener';
                link.className = 'link';
                link.textContent = say(item.label);
                parent.append(link);
            }
            if (scales && order.length) {
                const box = document.createElement('div');
                box.id = 'pxrf-tracks';
                box.style.cssText = 'margin:4px 0 8px';
                const head = document.createElement('div');
                head.className = 'grpnote';
                head.textContent = format('Core pXRF tracks: up to {0} elements, on fixed classes', maximum);
                box.append(head);
                const row = document.createElement('div');
                row.className = 'row';
                row.style.flexWrap = 'wrap';
                box.append(row);
                const ticks = [];
                const limit = () => { const full = ticks.filter(t => t.checked).length >= maximum; ticks.forEach(t => { t.disabled = full && !t.checked; }); };
                for (const element of order) {
                    const label = document.createElement('label'), tick = document.createElement('input');
                    tick.type = 'checkbox';
                    tick.id = `pxrf-track-${element}`;
                    tick.dataset.element = element;
                    tick.checked = ticked.includes(element);
                    label.style.cssText = 'display:inline-flex;gap:3px;margin:2px 8px 2px 0';
                    label.append(tick, document.createTextNode(element));
                    row.append(label);
                    ticks.push(tick);
                    tick.addEventListener('change', () => { selectTracks(ticks.filter(t => t.checked).map(t => t.dataset.element)); limit(); changed(); });
                }
                limit();
                if (scales.not_offered.length) {
                    const details = document.createElement('details'), summary = document.createElement('summary');
                    summary.textContent = format('Not offered ({0})', scales.not_offered.length);
                    details.append(summary);
                    for (const item of scales.not_offered) {
                        const line = document.createElement('div'), name = document.createElement('b');
                        name.textContent = item.element;
                        line.append(name, document.createTextNode(': '), document.createTextNode(item.reason));
                        line.style.margin = '4px 0';
                        details.append(line);
                    }
                    box.append(details);
                }
                parent.append(box);
            }
            if (!data.channels.length)
                return;
            const label = document.createElement('label');
            label.textContent = say('Drillhole log channel');
            const selector = document.createElement('select');
            selector.id = 'drill-log-channel';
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
            parent.append(legend);
            const swatch = (c, text, container = legend) => { const row = document.createElement('div'), sw = document.createElement('span'); sw.className = 'sw'; sw.style.background = css(c); row.append(sw, document.createTextNode(SceneInspection.value(text))); container.append(row); };
            function update() {
                legend.replaceChildren();
                const c = data.channels.find(c => c.key === active);
                if (c?.type === 'numeric' && c.minimum != null) {
                    const [minimum, maximum] = scale(c), palette = c.support === 'point' ? style.point_palette : style.numeric_palette;
                    const bar = document.createElement('div');
                    bar.style.cssText = 'height:12px;background:' + (minimum === maximum ? css(constant(palette)) : 'linear-gradient(to right,' + palette.map(css).join(',') + ')');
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
                if (c)
                    swatch(style.missing_color, say('No value recorded / gap'));
                else
                    holeKey().forEach(item => swatch(item.colour, item.text));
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
        return { get active() { return active; }, get meshes() { return meshes; }, get trackMeshes() { return trackMeshes; }, get picks() { return [...picks, ...trackPicks]; }, get ticked() { return ticked.slice(); },
            controls, selectTracks, trackLabels, legendHTML, refresh: () => { select(active); selectTracks(ticked); } };
    }
    // A batch of ribbons as one mesh.
    function merge(geometries) {
        const merged = { positions: [], normals: [], indices: [], uvs: [] };
        for (const geometry of geometries) {
            const offset = merged.positions.length / 3;
            merged.positions.push(...geometry.positions);
            merged.normals.push(...geometry.normals);
            merged.uvs.push(...(geometry.uvs || []));
            merged.indices.push(...geometry.indices.map(index => index + offset));
        }
        return merged;
    }
    return { create, colour, scale, details, pointDetails, trackDetails, trackColour, classRange, pieces, tubeGeometry, pointGeometry, ribbonGeometry, trackPlace, along, dashes, GLSL, drillLocations, applyView, applyMesh };
})();
