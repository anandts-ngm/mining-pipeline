// scene_inspection.js is generated from scene_inspection.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
const SceneInspection = (() => {
    // Details are built when they are shown, so their fixed words are in the page's language then.
    const say = (text) => typeof SceneI18n !== "undefined" ? SceneI18n.t(text) : text;
    const format = (template, ...values) => typeof SceneI18n !== "undefined" ? SceneI18n.format(template, ...values) : template.replace(/\{(\d)\}/g, (_, slot) => String(values[+slot] ?? ""));
    const finite = (value) => typeof value === "number" && Number.isFinite(value);
    const number = (value, digits = 1, unit = "") => finite(value) ? `${value.toLocaleString("en-US", { maximumFractionDigits: digits })}${unit ? " " + unit : ""}` : say("Unknown");
    const value = (item) => item == null || item === "" ? say("Unknown") : String(item);
    const interval = (row) => finite(row.from_m) && finite(row.to_m) ? `${number(row.from_m)}–${number(row.to_m)} m` : say("Unknown");
    const QUANTITY_NAMES = { susceptibility: "Magnetic susceptibility", mvi_amplitude: "Magnetisation amplitude (MVI)", chargeability: "Chargeability", resistivity: "Resistivity", conductivity: "Conductivity" };
    const quantity = (name) => { const known = QUANTITY_NAMES[String(name || "").toLowerCase()]; return known ? say(known) : value(name).replaceAll("_", " "); };
    function levelText(body) { const level = Number(body.level); if (!isFinite(level))
        return ""; const unit = body.unit || ""; return (unit === "SI" ? String(Number(level.toPrecision(2))) : level.toLocaleString("en", { maximumFractionDigits: 1 })) + (unit ? " " + unit : ""); }
    // A shell by its quantity and level, as the layer tree, legend, details and snapshot name it.
    // The chargeable ground split by the resistivity is drawn at its fit's chargeable threshold.
    const CLASS_NAMES = { chargeable_conductive: "Chargeable, conductive", chargeable_resistive: "Chargeable, resistive" };
    // A shell's certain core and widest extent are named by their shell and what they are.
    const CERTAINTY_NAMES = { core: "certain core, every member", widest: "widest extent, any member" };
    // Whether a body's run ranks barren ground above every deposit model (a page written before
    // 30 November 2026 says so by its evidence alone).
    function barrenFirst(deposit) { return deposit.barren_first ?? deposit.evidence === "barren"; }
    const weightPercent = (weight) => finite(weight) ? `${Math.round(100 * weight)}%` : "?";
    // A body a deposit-hypotheses run ranked: its rank in its area, its id, its leading deposit
    // model and that model's relative weight; barren ground's weight after it where the run ranks
    // barren ground first (the owner's decision of 3 December 2026: the candidate first).
    function depositName(deposit) {
        const lead = deposit.leading, model = lead ? `${say(lead.label)} · ${format("weight {0}", lead.relative_weight.toFixed(2))}` : say("no deposit model ranked");
        if (barrenFirst(deposit) && finite(deposit.barren_weight))
            return `#${deposit.rank} ${deposit.body} · ${model} · ${format("barren ground first, weight {0}", deposit.barren_weight.toFixed(2))}`;
        return `#${deposit.rank} ${deposit.body} · ${model}`;
    }
    // The short name of each deposit model of the catalogue (config/methodology/deposit_models.json,
    // by its key), which a body's label in the scene carries: the catalogue's full name is a
    // sentence that no label at licence scale has room for, and stays on the label's hover and
    // in the body's details. A model this table lacks is named in full.
    const SHORT_MODEL_NAMES = {
        porphyry_cu_mo: "Porphyry Cu-Mo", porphyry_mo: "Porphyry Mo", buried_intrusion: "Buried intrusion",
        cu_au_skarn: "Cu skarn", fe_zn_skarn: "Fe-Zn skarn", polymetallic_vein: "Polymetallic vein",
        epithermal_ag_au: "Epithermal Ag-Au", greisen: "Greisen Sn-W", intrusion_related_gold: "Intrusion-related Au",
        cu_zn_vms: "Cu-Zn VMS", pyritic_silicified_replacement: "Pyritic replacement", barren_lithology: "Barren rock",
    };
    // A body's band of evidence as its label words it. A page written before 30 November 2026
    // records barren ground ranked first as a band of its own, which its label says in its last
    // words instead.
    const EVIDENCE_LABELS = {
        weak: "weak evidence", positive: "positive evidence", strong: "strong evidence", "very strong": "very strong evidence",
    };
    /** A body's label in the scene: its rank in its area, its leading deposit model's short name,
        that model's weight as a percentage and the band of its evidence, and "barren ground
        first" with barren ground's weight after them where its run ranks barren ground first. The candidate is
        named first on every body, so a body reads by what it may hold (the owner's decisions of 3
        December 2026), and every body says how strong its evidence is, so a label never reads as
        a target's on evidence too weak to glow (the owner's decisions of 4 December 2026). */
    function depositLabel(deposit) {
        const lead = deposit.leading, short = lead ? say(SHORT_MODEL_NAMES[lead.model] ?? lead.label) : say("no deposit model ranked");
        const band = EVIDENCE_LABELS[deposit.glow ?? deposit.evidence ?? ""];
        const words = [`#${deposit.rank} ${short}`, ...(lead ? [weightPercent(lead.relative_weight)] : []), ...(band ? [say(band)] : [])];
        if (barrenFirst(deposit))
            words.push(format("barren ground first ({0})", weightPercent(deposit.barren_weight)));
        return words.join(" · ");
    }
    function shellName(body) {
        const key = String(body.quantity || "").toLowerCase();
        if (body.certainty) {
            const { certainty, ...shell } = body;
            return `${shellName(shell)} · ${say(CERTAINTY_NAMES[certainty])}`;
        }
        if (body.deposit)
            return depositName(body.deposit);
        if (key === "coincidence")
            return format("Coincidence {0}", body.name);
        if (CLASS_NAMES[key])
            return `${say(CLASS_NAMES[key])} (${say("chargeable threshold")})`;
        if (!QUANTITY_NAMES[key] || body.level == null)
            return body.name;
        const tag = body.level_kind === "absolute" ? say(key === "chargeability" ? "chargeable threshold" : "fixed cutoff") : (body.percentile != null ? `P${Math.round(body.percentile)}` : "");
        return `${quantity(key)} ≥ ${levelText(body)}${tag ? ` (${tag})` : ""}`;
    }
    /** The level a shell is listed under in its area of the layer tree, as the key the tree
        groups by and the group's name: a fixed level by its quantity and value, which reads alike
        in every model; a chargeable threshold, which is its own fit's, and a class of chargeable
        ground, which lies at that threshold, by their quantity alone; a percentile by its
        quantity and rank, which is relative to its own model. */
    function levelGroup(body) {
        const key = String(body.quantity || "").toLowerCase();
        if (CLASS_NAMES[key])
            return [key, shellName(body)];
        if (body.level_kind === "absolute")
            return key === "chargeability" ? [key, `${quantity(key)} (${say("chargeable threshold")})`] : [`${key}\n${body.level}\n${body.unit || ""}`, shellName(body)];
        if (body.percentile != null)
            return [`${key}\nP${body.percentile}`, `${quantity(key)} ≥ P${Math.round(body.percentile)}`];
        return [`${key}\n${body.name}`, shellName(body)];
    }
    function element(channel) {
        const label = channel.label.replace(" | source label", "").replace(" | chemical", " (chemical)");
        return label.replace(/^([A-Za-z0-9]+) \(([^)]+)\)/, (_, symbol, name) => `${name[0].toUpperCase()}${name.slice(1)} (${symbol})`);
    }
    function historicalDetails(record) {
        if (!record)
            return { rows: [["Assays", say("No records")]], sections: [] };
        const samples = record.samples || [], lithology = record.lithology || [], channels = record.assay_channels || [];
        const sections = [], rows = [["Samples", String(samples.length)]];
        if (channels.length)
            sections.push({ title: "Recorded peaks", open: true, table: {
                    columns: [["element", "Element"], ["peak", "Peak"], ["interval", "Depth"]],
                    records: channels.map(c => ({ element: element(c), peak: number(c.maximum, 8, c.unit), interval: interval(c.peak || {}) }))
                } });
        else
            rows.push(["Assays", say("No results recorded")]);
        if (lithology.length)
            sections.push({ title: format("Geology log ({0})", lithology.length), table: {
                    columns: [["interval", "Depth"], ["description", "Rock and mineralization"]],
                    records: lithology.map(r => ({ interval: interval(r), description: r.description || say("No description") }))
                } });
        if (samples.length) {
            const fields = [...new Set(channels.map(c => c.field))];
            const name = (field) => {
                const matched = channels.filter(c => c.field === field);
                const symbols = [...new Set(matched.map(c => c.label.split(" ")[0]))].join("/");
                return `${symbols}${field.includes("_chem") ? " " + say("chem.") : ""} ${matched[0]?.unit || ""}`;
            };
            sections.push({ title: format("Samples ({0})", samples.length), table: {
                    columns: [["sample_id", "Sample"], ["interval", "Depth"], ...fields.map((f) => [f, name(f)])],
                    records: samples.map(r => ({ ...r, interval: interval(r) }))
                } });
        }
        return { rows, sections };
    }
    function drillBasis(hole) {
        return [['path_basis', 'Display trajectory'], ['position_basis', 'Position basis'],
            ['elevation_basis', 'Elevation basis'], ['survey_record', 'Survey / trajectory source'],
            ['azimuth_reference', 'Display north reference']]
            .filter(([key]) => hole[key] != null && hole[key] !== '').map(([key, label]) => [label, value(hole[key])]);
    }
    function evidenceSections(record, attributes = {}) {
        const rows = [];
        for (const [key, item] of Object.entries(attributes)) {
            if (item == null || item === '' || !/source|locator|record|qa_|note|unit|wavelength|uncertainty|confidence|datum|resolution/i.test(key))
                continue;
            rows.push([key.replaceAll('_', ' '), typeof item === 'object' ? JSON.stringify(item) : String(item)]);
        }
        for (const [key, label] of [['role', 'Evidence role'], ['qualification', 'Qualification'], ['dataset_manifest', 'Canonical scientific contract'], ['scientific_metadata', 'Source and scientific metadata']]) {
            if (record[key] != null)
                rows.push([label, typeof record[key] === 'object' ? JSON.stringify(record[key], null, 2) : String(record[key])]);
        }
        return rows.length ? [{ title: 'Source and qualification', rows }] : [];
    }
    // A hole a drill calculation designed: how it ranks, what its hole-value run makes of it and
    // what the calculation predicts along it, each interval along the hole and below its collar.
    const PROPOSED_CLASSES = { resource: "Resource hole", exploration: "Exploration hole" };
    // Every proposed hole names how the run chose it, so a near-miss, deposit-body or best
    // exploration hole is never read as a target hole; TIER_TAGS are the sidebar's short forms and
    // TIER_KEYS the legend's lines, each led by the code the tier's ids carry.
    const TIER_NAMES = { target: "Target hole", "near miss": "Near-miss hole: not a target",
        "deposit body": "Deposit-body hole: not a target", "best exploration": "Best exploration hole: not a target" };
    const TIER_TAGS = { "near miss": "near miss, not a target", "deposit body": "deposit body, not a target",
        "best exploration": "best exploration, not a target" };
    const TIER_KEYS = { "near miss": "NM: near-miss hole, not a target",
        "deposit body": "DB: deposit-body hole, through a deposit-hypothesis body that glows; not a target",
        "best exploration": "EX: best exploration hole, not a target" };
    const INTERVAL_KINDS = { "deposit body": "Deposit body", "target zone": "Target zone", "target ground": "Target ground", rock: "Predicted rock", grade: "Grade" };
    const usd = (amount) => finite(amount) ? `USD ${Math.round(amount).toLocaleString("en-US")}` : say("Unknown");
    const fraction = (share) => finite(share) ? share.toFixed(2) : say("Unknown");
    const percent = (range) => range && range.length === 2 ? `${Math.round(100 * range[0])}–${Math.round(100 * range[1])}%` : say("Unknown");
    function expected(row) {
        if (row.kind === "deposit body")
            return format("{0}: {1}, Bayes factor {2} against barren ground", row.body ?? "", say(row.model ?? "None"), number(row.bayes_factor, 1));
        if (row.kind === "target zone") {
            const parts = (row.minerals || []).map(mineral => say(mineral));
            parts.push(format("hit fraction {0}; expected {1} m inside", fraction(row.hit_fraction), number(row.expected_target_m)));
            const [entryLow, , entryHigh] = row.entry_m || [], [exitLow, , exitHigh] = row.exit_m || [];
            if (finite(entryLow) && finite(entryHigh) && finite(exitLow) && finite(exitHigh))
                parts.push(format("entry {0}–{1} m, exit {2}–{3} m (P10–P90)", number(entryLow), number(entryHigh), number(exitLow), number(exitHigh)));
            return parts.join("; ");
        }
        if (row.kind === "target ground")
            return format("target in {0} of realisations", percent(row.share));
        if (row.kind === "rock")
            return format("in {0} of geological models", percent(row.share));
        return format("P({0} > {1} {2}) {3}; expected {4} {2}", row.element, row.cutoff, row.unit, fraction(row.probability), number(row.expected_grade, 3));
    }
    function proposalDetails(hole, epsg) {
        const p = hole.proposal, tier = p.tier || "target";
        const rows = [["Area", hole.area ? say(hole.area) : say("Licence-wide")], ["Tier", say(TIER_NAMES[tier] || TIER_NAMES.target)],
            ["Rank", format(p.rank_basis === "value" ? "{0} of {1}, by the value of its information less its cost" : "{0} of {1}, in its drill programme's order", p.rank, p.drawn)],
            ["Class", p.hole_class ? say(PROPOSED_CLASSES[p.hole_class]) : say("Not classed: no hole-value run")]];
        if (p.value_run)
            rows.push(["Value of information", format("{0} ± {1} (standard error)", usd(p.value_of_information_usd), usd(p.value_of_information_se_usd))], ["Cost", usd(p.hole_cost_usd)], ["Net value", usd(p.net_value_of_information_usd)]);
        rows.push(["Hit fraction", finite(p.deviated_hit_fraction) ? format("{0} on the planned path; {1} over its deviated paths", fraction(p.hit_fraction), fraction(p.deviated_hit_fraction)) : fraction(p.hit_fraction)]);
        if (p.information_target)
            rows.push(["Target tested", say(p.information_target)]);
        rows.push(["Azimuth", number(hole.azimuth_deg, 1, "°")], ["Dip", number(hole.dip_deg, 1, "°")], ["Planned length", number(hole.depth_m, 1, "m")]);
        const intervals = { title: "Predicted intervals", open: true, table: {
                columns: [["kind", "Interval"], ["along", "Along the hole"], ["vertical", "Vertical depth"], ["expected", "Expected"], ["named", "Model class"]],
                records: p.intervals.map(row => ({ kind: say(INTERVAL_KINDS[row.kind]), along: `${number(row.from_m)}–${number(row.to_m)} m`,
                    vertical: `${number(row.vertical_from_m)}–${number(row.vertical_to_m)} m`, expected: expected(row), named: row.rock ?? row.region_id ?? row.element ?? "" }))
            } };
        const runs = [["Drill run", p.drill_run], ["Design", p.design_id], [tier === "target" ? "Target volume" : "Ground tested", p.region_id],
            ["Candidate", say(p.candidate === "programme" ? "Programme hole" : "Pareto-optimal option")]];
        if (p.value_run)
            runs.push(["Hole-value run", p.value_run], ["Hole-value rank", format("{0} of {1} candidates", p.hole_value_rank, p.candidates)]);
        const collar = [["CRS", `EPSG:${epsg}`], ["Easting", number(hole.e, 2)], ["Northing", number(hole.n, 2)], ["Elevation", number(hole.z, 2, "m")], ...drillBasis(hole)];
        return { title: hole.id, id: hole.id, exploration: true, subtitle: tier === "target" ? "Proposed drill hole" : "Proposed drill hole: not a target", rows,
            sections: [...bodySections(p), intervals, ...crossingSections(hole), { title: "Runs", rows: runs }, { title: "Collar details", rows: collar }] };
    }
    // The deposit-hypothesis body a deposit-body hole is aimed through: which body, how its run
    // ranks it, how strongly its evidence favours its leading model, and where the hole runs
    // through it and through other bodies.
    function bodySections(p) {
        const b = p.deposit_body;
        if (!b)
            return [];
        const rows = [["Body", b.body ?? say("Unknown")], ["Area", b.area ? say(b.area) : say("Outside the detail areas")],
            ["Rank", format("{0} of {1} in its area, by its leading deposit model's Bayes factor against barren ground", b.rank ?? "", b.ranked ?? "")],
            ["Leading deposit model", b.model_label ? say(b.model_label) : say("None")],
            ["Bayes factor against barren ground", number(b.bayes_factor, 1)]];
        if (b.band)
            rows.push(["Evidence (Kass and Raftery, 1995)", say(EVIDENCE_WORDS[b.band] ?? b.band)]);
        rows.push(["Through the body", format("{0}–{1} m along the hole, {2} m inside", number(b.from_m), number(b.to_m), number(b.metres))]);
        if (finite(b.crossing_share))
            rows.push(["Share of its deviated paths through the body", fraction(b.crossing_share)]);
        rows.push(["Deposit-hypothesis body", b.target ?? ""]);
        const sections = [{ title: "Deposit body tested", open: true, rows }];
        if (b.crossed.length)
            sections.push({ title: "Other bodies crossed", open: true, table: {
                    columns: [["interval", "Downhole depth"], ["body", "Body"], ["model", "Leading deposit model"], ["band", "Evidence (Kass and Raftery, 1995)"]],
                    records: b.crossed.map(c => ({ interval: interval(c), body: c.body, model: c.model ? say(c.model) : say("None"), band: say(EVIDENCE_WORDS[c.band] ?? c.band) }))
                } });
        return sections;
    }
    // Where a hole passes through a deposit-hypothesis body, each stretch with its body and the
    // colour it is drawn in.
    function crossingSections(hole) {
        if (!hole.deposit_crossings?.length)
            return [];
        return [{ title: "Inside deposit bodies", open: true, table: { columns: [["interval", "Downhole depth"], ["body", "Body"], ["rank", "Rank"], ["model", "Leading deposit model"], ["colour", "Colour"]],
                    records: hole.deposit_crossings.map(c => ({ interval: interval(c), body: c.body, rank: format("{0} of {1} in its area", c.rank, c.ranked), model: c.leading_model ? say(c.leading_model) : say("None"), colour: c.colour })) } }];
    }
    // A trench a drill calculation designed: what it tests, how it is laid and dug on the terrain,
    // what it would cost to dig and sample, and what it would settle.
    const TRENCH_GROUNDS = { target: "Target volume {0}", "near miss": "Near miss {0}: not a target", "shared anomaly": "Shared surface anomaly {0}: not a target",
        "deposit body": "Deposit body {0}: not a target" };
    // A deposit-body trench's class, as a hole-value run gives it by what the trench would tell
    // about its body against its cost; one without a declared trench price cannot be classed.
    const TRENCH_CLASSES = { "exploration trench": "Exploration trench", "not worth digging": "Not worth digging",
        "not costed": "Not costed: no trench price declared" };
    const BASE_RATES = { low: "The low published base rate", high: "The high published base rate" };
    const STRIKE_SOURCES = { "declared plane": "the declared plane", "measured attitudes": "the measured attitudes", "mapped traces": "the mapped traces", "the ground's tabular shape": "the ground's own shape" };
    const EVIDENCE_FAMILIES = { "IP sections": "IP sections", "soil anomalies": "Soil anomalies", "mapped veins": "Mapped veins" };
    function trenchDug(t) {
        const parts = [], stepped = t.stepped_m ?? 0, trench = (t.trench_m ?? 0) - stepped;
        if (trench > 0)
            parts.push(format("{0} m trench", number(trench, 0)));
        if (stepped > 0)
            parts.push(format("{0} m stepped trench", number(stepped, 0)));
        if ((t.pits ?? 0) > 0)
            parts.push(format("{0} pits", t.pits));
        if ((t.undug_m ?? 0) > 0)
            parts.push(format("{0} m too steep to dig", number(t.undug_m, 0)));
        if ((t.shortened_m ?? 0) > 0)
            parts.push(format("shortened {0} m at its ends", number(t.shortened_m, 0)));
        return parts.join("; ") || say("Unknown");
    }
    function proposedTrenchDetails(t) {
        const kind = t.ground_kind || "target", body = kind === "deposit body";
        const rows = [["Tests", format(TRENCH_GROUNDS[kind] || "{0}", body ? t.body_id ?? t.region_id : t.region_id)]];
        if (body) {
            rows.push(["Class", t.trench_class ? say(TRENCH_CLASSES[t.trench_class] ?? t.trench_class) : say("Not classed: no hole-value run")]);
            if (t.value_run)
                rows.push(["Value of information", usd(t.value_of_information_usd)], ["Net value", usd(t.net_value_of_information_usd)]);
            if (t.value_run && t.base_rate)
                rows.push(["Valued at", say(BASE_RATES[t.base_rate] ?? t.base_rate)]);
        }
        if (finite(t.programme_rank))
            rows.push(["Rank", format("{0} of {1}, by what it would settle", t.programme_rank, t.drawn)]);
        if (t.families?.length)
            rows.push(["Evidence agreeing", t.families.map(family => say(EVIDENCE_FAMILIES[family] || family)).join("; ")]);
        rows.push(["Length", number(t.length_m, 0, "m")], ["Azimuth", number(t.azimuth_deg, 0, "°")]);
        if (finite(t.strike_deg))
            rows.push(["Strike", format("{0}° ({1})", Math.round(t.strike_deg), say(STRIKE_SOURCES[t.strike_source || ""] || value(t.strike_source)))]);
        if (finite(t.trench_m)) {
            rows.push(["Dug as", trenchDug(t)], ["Volume to dig", number(t.volume_m3, 0, "m³")], ["Channel samples", value(t.samples)], ["Cost", finite(t.cost_usd) ? usd(t.cost_usd) : say("No cost declared")], ["Information", format("{0} ± {1} nats about the competing interpretations", number(t.information_gain_nats, 3), number(t.information_gain_se_nats, 3))]);
        }
        rows.push(["Expected target", format("{0} m, P10–P90 {1}–{2} m", number(t.expected_target_m), number(t.target_m_p10, 0), number(t.target_m_p90, 0))], ["Share crossing target", fraction(t.crossing_fraction)], ["Steepest ground", number(t.slope_max_deg, 0, "°")]);
        const runs = [["Drill run", t.run], ["Design", t.design_id]];
        if (body && t.value_run)
            runs.push(["Hole-value run", t.value_run]);
        // The channel the view cuts, as its design states it; a page written before 30 November
        // 2026 drew the trench as a line and records none.
        const drawn = [["Status", say("Planned, not dug")]];
        if (finite(t.depth_m) && finite(t.floor_width_m) && finite(t.top_width_m)) {
            drawn.push(["Trench and stepped trench", format("{0} m deep, {1} m wide at the floor and {2} m at the ground", number(t.depth_m, 2), number(t.floor_width_m, 2), number(t.top_width_m, 2))]);
            if (finite(t.pit_width_m) && finite(t.pit_depth_m))
                drawn.push(["Pits", format("{0} m square, {1} m deep", number(t.pit_width_m, 2), number(t.pit_depth_m, 2))]);
            drawn.push(["Drawn", say("Cut into the ground at the design's dimensions, in one colour; a dashed line where nothing is dug")]);
            if (t.source)
                drawn.push(["Dimensions from", say(t.source)]);
        }
        const subtitle = kind === "target" ? "Proposed trench" : body ? "Proposed trench: deposit body, not a target" : "Proposed trench: not a target";
        return { title: t.id, id: t.id, exploration: true, subtitle, rows: [...drawn, ...rows], sections: [...trenchBodySections(t), { title: "Runs", rows: runs }] };
    }
    // The deposit-hypothesis body a deposit-body trench is laid across, named as a deposit-body
    // hole's details name the body it is aimed through.
    function trenchBodySections(t) {
        if (t.ground_kind !== "deposit body")
            return [];
        const rows = [["Body", t.body_id ?? say("Unknown")]];
        if (finite(t.body_area_rank))
            rows.push(["Rank", format("{0} of {1} in its area, by its leading deposit model's Bayes factor against barren ground", t.body_area_rank, t.body_area_ranked ?? "")]);
        rows.push(["Leading deposit model", t.body_model_label ? say(t.body_model_label) : say("None")], ["Bayes factor against barren ground", number(t.body_bayes_factor, 1)]);
        if (t.body_band)
            rows.push(["Evidence (Kass and Raftery, 1995)", say(EVIDENCE_WORDS[t.body_band] ?? t.body_band)]);
        rows.push(["Across the body", format("{0} m dug or pitted across its own cells", number(t.body_m, 0))]);
        if (t.body_hole)
            rows.push(["Deposit-body hole through it", t.body_hole]);
        rows.push(["Deposit-hypothesis body", t.body_target ?? ""]);
        return [{ title: "Deposit body tested", open: true, rows }];
    }
    function drillDetails(hole, epsg) {
        if (hole.proposal)
            return proposalDetails(hole, epsg);
        const proposed = hole.kind === "proposed", history = proposed ? null : historicalDetails(hole.historical);
        const local = hole.coordinate_mode === 'local_hole';
        const depth = hole.collar_only ? say("Never recorded") : number(local ? (hole.display_extent_m ?? hole.depth_m) : hole.depth_m, 1, "m");
        const rows = [[local ? 'Logged display extent' : 'Depth', depth], [local ? 'Local X' : 'Easting', number(hole.e, 2)], [local ? 'Local Y' : 'Northing', number(hole.n, 2)]];
        if (local)
            rows.push(['Spatial basis', say('Illustrative local metres; no authoritative collar or licence alignment')], ['Display extent basis', hole.depth_extent_basis || say('Recorded log coverage, not an end-of-hole declaration')]);
        rows.push(...drillBasis(hole));
        if (proposed)
            rows.push(["Azimuth", number(hole.azimuth_deg, 1, "°")], ["Dip", number(hole.dip_deg, 1, "°")]);
        if (history)
            rows.push(...history.rows);
        if (proposed && hole.rig)
            rows.push(["Rig", `${hole.rig}${hole.core_size ? " / " + hole.core_size : ""}`]);
        if (finite(hole.reported_depth_m))
            rows.push(["Reported drilled length", number(hole.reported_depth_m, 1, "m")]);
        const updated = Array.isArray(hole.model_intervals);
        if (proposed && !updated && finite(hole.target_intercept_from_m) && finite(hole.target_intercept_to_m))
            rows.push(["Target interval", `${number(hole.target_intercept_from_m)}–${number(hole.target_intercept_to_m)} m`]);
        const collar = [["CRS", local ? say('LOCAL metres — CRS unknown') : `EPSG:${epsg}`], [local ? 'Relative Z (not RL)' : 'Elevation', number(hole.z, 2, "m")]];
        if (local)
            collar.push(['Elevation basis', hole.elevation_basis || say('Relative origin; RL and vertical datum unknown')]);
        if (!proposed)
            collar.push(["Azimuth", number(hole.azimuth_deg, 1, "°")], ["Dip", number(hole.dip_deg, 1, "°")]);
        if (proposed && finite(hole.z) && finite(hole.z1))
            collar.push(["Vertical depth", number(hole.z - hole.z1, 1, "m")]);
        const register = hole.historical?.register || {};
        for (const [key, label] of [["year", "Year"], ["area", "Area"], ["occurrence", "Occurrence"], ["profile", "Line"], ["picket", "Station"]])
            if (register[key] != null && register[key] !== "")
                collar.push([label, value(register[key])]);
        const models = updated ? [hole.model_intervals.length ? { title: "Updated model intervals", open: true, table: { columns: [["model", "Model"], ["interval", "Downhole depth"]], records: hole.model_intervals.map(r => ({ model: value(r.model).replaceAll("_", " "), interval: interval(r) })) } } : { title: "Updated model intervals", rows: [["Above selected threshold", say("None")]] }] : [];
        return { title: hole.id || say("Drill hole"), ...(hole.id ? { id: hole.id } : {}), exploration: proposed, subtitle: proposed ? (hole.stage === 'COMMITTED' ? 'Committed design · Retained drill path' : `${hole.stage || "Proposed"} · Planned drill hole`) : hole.kind === 'current' ? 'Current drill hole' : "Historical drill hole", rows,
            sections: [...crossingSections(hole), ...models, ...(history?.sections || []), { title: "Collar details", rows: collar }, ...evidenceSections(hole)] };
    }
    function partRows(part) {
        const rows = [];
        for (const [key, label, unit] of [["volume_m3", "Volume", "m³"], ["strike_length_m", "Length", "m"], ["across_strike_width_m", "Width", "m"],
            ["vertical_extent_m", "Height", "m"], ["depth_to_top_m", "Top depth", "m"], ["depth_to_base_m", "Base depth", "m"],
            ["strike_azimuth_deg", "Geometric long-axis bearing", "°"], ["dip_deg", "Geometric axis inclination", "°"], ["mean_inclination_deg", "Magnetic inclination", "°"], ["mean_declination_deg", "Magnetic declination", "°"]]) {
            if (finite(part[key]))
                rows.push([label, number(part[key], 1, unit)]);
        }
        for (const key of ["centroid_basis", "orientation_basis", "orientation_basis_description"])
            if (part[key])
                rows.push([key.replaceAll('_', ' '), String(part[key])]);
        return rows;
    }
    function vertexBounds(vertices) {
        if (!vertices.length)
            return null;
        const bounds = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
        for (let i = 0; i < vertices.length; i += 3)
            for (let axis = 0; axis < 3; axis++) {
                const item = vertices[i + axis];
                if (!finite(item))
                    return null;
                bounds[axis] = Math.min(bounds[axis], item);
                bounds[axis + 3] = Math.max(bounds[axis + 3], item);
            }
        return bounds;
    }
    // How the surface drawn for a shell was made (scene_compose.drawn_surface): the grid it was
    // contoured on, the smoothing of its model before and of its surface after.
    function surfaceRows(drawn) {
        if (!drawn)
            return [];
        const refine = Number(drawn.refine) || 1, sigma = Number(drawn.model_sigma_cells) || 0, taubin = Number(drawn.taubin_iterations) || 0;
        return [
            ["Contouring grid", refine > 1 ? format("{0} times finer than the model's cells, interpolated linearly between their centres", refine) : say("The model's own cells")],
            ["Model smoothing", sigma > 0 ? format("Gaussian, σ = {0} × cell size, before contouring", number(sigma, 2)) : say("None: the model as inverted")],
            ["Surface smoothing", taubin > 0 ? format("{0} Taubin iterations, pass band {1}", taubin, number(drawn.taubin_pass_band, 3)) : say("None: left as contoured")],
        ];
    }
    const percentOf = (share) => finite(share) ? `${number(100 * share, 0)} %` : say("Unknown");
    // How many members of the model's sensitivity ensemble draw a body, counted on its cells.
    function agreementRows(agreement) {
        if (!agreement)
            return [];
        return [["Ensemble members", String(agreement.members)],
            ["Held by every member", format("{0} of the body's volume", percentOf(agreement.all_members_share))],
            ["Members agreeing, on average", percentOf(agreement.mean_agreement)],
            ["Body volume", number(agreement.volume_m3, 0, "m³")],
            ["Certain core volume", number(agreement.core_volume_m3, 0, "m³")],
            ["Widest extent volume", number(agreement.widest_volume_m3, 0, "m³")],
            ["Counted on", agreement.basis]];
    }
    function heading(item) { return [item.heading.scope_area && say(item.heading.scope_area), item.heading.scope_method && say(item.heading.scope_method)].filter(Boolean).join(" — "); }
    // What a decision may take from a shell's model, as its run records it.
    function decisionRows(body) {
        return [["decision_use", "Decision use"], ["decision_basis", "Decision basis"]].filter(([key]) => body[key]).map(([key, label]) => [label, body[key]]);
    }
    function locationRows(epsg, bounds) {
        const location = [["CRS", `EPSG:${epsg}`]];
        if (bounds)
            for (let a = 0; a < 3; a++)
                location.push([["Easting", "Northing", "Elevation"][a], `${number(bounds[a], 1)}–${number(bounds[a + 3], 1)} m`]);
        return location;
    }
    // The ground a magnetic and a chargeable body both hold: how much, where and how sure, then
    // of which bodies, how it is drawn and what decisions its models support.
    function coincidenceDetails(body, epsg, bounds) {
        const c = body.coincidence, magnetic = c.magnetic_body, chargeable = c.chargeable_body;
        const rows = [["Type", say("Magnetic and chargeable coincidence")], ["Volume", number(c.volume_m3, 0, "m³")],
            ["Top depth", number(c.depth_to_top_m, 1, "m")], ["Share of the magnetic body", percentOf(c.magnetic_share)],
            ["Share of the chargeable body", percentOf(c.chargeable_share)], ["Share inside both depths of investigation", percentOf(c.inside_both_doi_share)]];
        const drawn = [["Pieces", String(c.pieces)], ["Cells", format("{0} cells of {1} m", c.cells, c.cell_m)], ...surfaceRows(body.surface_smoothing)];
        const side = (item, digits) => [["Body", item.id], ["Inversion", heading(item) || item.model], ["Model", item.model],
            ["Level", number(item.level, digits, item.unit)], ["Level basis", say(item.level_basis)], ["Body volume", number(item.volume_m3, 0, "m³")]];
        const decision = decisionRows(body);
        return { title: shellName(body), id: body.name, exploration: true, subtitle: "Magnetic and chargeable coincidence", rows,
            sections: [{ title: "Magnetic body", open: true, rows: side(magnetic, 4) }, { title: "Chargeable body", open: true, rows: side(chargeable, 2) },
                { title: "How it is drawn", open: true, rows: drawn }, ...(decision.length ? [{ title: "Model and fit", open: true, rows: decision }] : []),
                { title: "Location", rows: locationRows(epsg, bounds) }] };
    }
    // What a deposit-hypothesis body's band of evidence says, and how the view glows it (barren
    // ground ranked first is the band a page written before 30 November 2026 records).
    const EVIDENCE_WORDS = {
        barren: "barren ground ranked first",
        weak: "a Bayes factor below 3, not worth more than a bare mention: no glow",
        positive: "positive, a Bayes factor of 3 to 20: faint glow",
        strong: "strong, a Bayes factor of 20 to 150: bright glow",
        "very strong": "very strong, a Bayes factor above 150: brightest glow",
    };
    // The same bands in a word each, with the glow, for a body's essentials.
    const EVIDENCE_SHORT = {
        weak: ["weak", "no glow"], positive: ["positive", "faint glow"], strong: ["strong", "bright glow"], "very strong": ["very strong", "brightest glow"],
    };
    // The band shows as a tag before its Bayes factor and glow (the owner's decision of 4
    // December 2026), as Blueprint's tag shows a short state.
    function evidenceRow(deposit) {
        const band = deposit.glow ?? deposit.evidence, short = band ? EVIDENCE_SHORT[band] : undefined, lead = deposit.leading;
        if (!short)
            return ["Evidence", band ? say(EVIDENCE_WORDS[band] ?? band) : say("Unknown")];
        return ["Evidence", lead ? format("Bayes factor {0} ({1})", lead.factor_text, say(short[1])) : say(short[1]), { tag: say(short[0]) }];
    }
    /** What a reader asks of a body first (the owner's request of 4 December 2026), one row
        each: its length and width, the extents of its footprint along the principal axes of its
        columns; its thickness, the mean vertical distance through it (its volume over its plan
        area); and how far below the ground it lies, from its top to its base; then its height
        and volume. A body measured before 2 December 2026 has no plan dimensions and gives its
        depth and volume alone. */
    function sizeEssentials(size) {
        const depth = ["Depth below ground", finite(size.depth_to_top_m) && finite(size.depth_to_base_m)
                ? format("{0}–{1} m, top to base", number(size.depth_to_top_m), number(size.depth_to_base_m)) : say("Unknown")];
        const volume = ["Volume", number(size.volume_m3, 0, "m³")];
        if (!finite(size.plan_length_m))
            return [depth, volume];
        return [["Length", number(size.plan_length_m, 0, "m")], ["Width", number(size.plan_width_m, 0, "m")],
            ["Thickness", finite(size.mean_vertical_thickness_m) ? format("{0} m, mean vertical", number(size.mean_vertical_thickness_m, 0)) : say("Unknown")],
            depth, ["Height", number(size.vertical_extent_m, 0, "m")], volume];
    }
    /** What a reader needs of a deposit-hypothesis body at a glance, in this order: its leading
        deposit model and barren ground with their relative weights, its evidence, its rank in its
        area, then its length, width, thickness, depth below ground, height and volume
        (``sizeEssentials``). The hover card shows the first two. */
    function depositEssentials(deposit) {
        const lead = deposit.leading, first = barrenFirst(deposit), weighed = finite(deposit.barren_weight);
        const barren = weighed ? (first ? format("{0}, ranked first", percentOf(deposit.barren_weight)) : percentOf(deposit.barren_weight)) : say(first ? "Ranked first" : "Unknown");
        const model = lead ? `${say(lead.label)}, ${percentOf(lead.relative_weight)}` : say("None");
        return [lead && deposit.model_colour ? ["Leading deposit model", model, { swatch: deposit.model_colour }] : ["Leading deposit model", model],
            ["Barren ground", barren], evidenceRow(deposit),
            ["Rank", deposit.area ? format("{0} of {1} in {2}", deposit.rank, deposit.ranked, say(deposit.area)) : format("{0} of {1} outside the detail areas", deposit.rank, deposit.ranked)],
            ...sizeEssentials(depositDimensions(deposit))];
    }
    const depositDimensions = (d) => ({ ...d, depth_to_top_m: d.depth_from_m, depth_to_base_m: d.depth_to_m });
    // The kind of inventory body a deposit-hypotheses run ranked.
    const DEPOSIT_SOURCES = { magnetic: "Magnetic body", electrical: "Chargeable body" };
    // What a deposit body's fill says (color_ramps.BODY_FILL_COLOURS), in the legend's order.
    const FILL_NAMES = { chargeability: "Chargeability", magnetic: "Magnetic susceptibility or magnetisation", resistivity: "Resistivity or conductivity" };
    // The bands of evidence a deposit body glows in (scene_page.GLOW); in the others it is drawn
    // see-through.
    const GLOWING_BANDS = { positive: true, strong: true, "very strong": true };
    // How a deposit body is drawn: solid where it glows and see-through where it does not, and
    // in what colour. A page written before the bodies were filled by their quantity (7 December
    // 2026) records no fill, and fills its bodies in their leading deposit models' colours.
    function depositDrawn(d) {
        const glows = !!GLOWING_BANDS[d.glow ?? d.evidence ?? ""];
        const how = say(glows ? "Solid, as every body that glows is." : "See-through, as every body that does not glow is, so what lies inside it shows.");
        const colour = d.fill
            ? format("Filled in the colour of what was measured, {0}; the dot on its label is its leading deposit model's colour, which Colour bodies by deposit model, under Display, fills it in instead.", say(FILL_NAMES[d.fill] ?? d.fill))
            : say("In its leading deposit model's colour.");
        const barren = barrenFirst(d) ? [say("Its run ranks barren ground above every deposit model, so barren ground is the likelier, which its label says; it glows by its Bayes factor all the same.")] : [];
        return [how, colour, ...barren].join(" ");
    }
    // A body a deposit-hypotheses run ranked: its essentials, then how it is drawn and why, how
    // the run ranks the deposit models for it, its size and depth in full, and the model and
    // inventory body it was drawn from.
    function depositDetails(body, epsg, bounds) {
        const d = body.deposit, lead = d.leading, band = d.glow ?? d.evidence;
        const drawn = [["Drawn", depositDrawn(d)]];
        if (band)
            drawn.push(["Evidence (Kass and Raftery, 1995)", say(EVIDENCE_WORDS[band])]);
        const ranking = { title: "Deposit models", open: true,
            rows: [["Rank", format("{0} of {1} in its area, by its leading deposit model's Bayes factor against barren ground", d.rank, d.ranked)]], table: {
                columns: [["rank", "Rank"], ["model", "Model"], ["factor", "Bayes factor against barren ground"], ["weight", "Relative weight"]],
                records: d.models.map(item => ({ rank: item.rank, model: say(item.label), factor: item.barren ? say("reference (1)") : item.factor_text, weight: item.relative_weight.toFixed(2) }))
            } };
        const source = [["Drawn from", say(DEPOSIT_SOURCES[d.method] || d.method)], ["Body", d.body], ["Model", d.model],
            ["Level", number(d.level, d.unit === "SI" ? 4 : 2, d.unit)], ["Level basis", say(d.level_basis)], ...surfaceRows(body.surface_smoothing), ...decisionRows(body)];
        const named = lead ? say(lead.label) : say("no deposit model ranked");
        return { title: `${d.body} · ${named}`, id: d.body, exploration: true, subtitle: "Deposit-hypothesis body", rows: depositEssentials(d),
            sections: [{ title: "How it is drawn", open: true, rows: drawn }, ranking, { title: "Size and depth", open: true, rows: depositSize(d) }, { title: "Drawn from", open: true, rows: source },
                { title: "Runs", rows: [["Deposit-hypotheses run", d.run], ["Target", d.target]] }, { title: "Location", rows: locationRows(epsg, bounds) }] };
    }
    // How deep a body of model cells lies and how big it is, in full, measured on its own cells
    // (body_dimensions.of_cells); a deposit body of a page written before 2 December 2026 has no
    // plan dimensions.
    function sizeRows(size) {
        const rows = [["Top depth", number(size.depth_to_top_m, 1, "m")], ["Base depth", number(size.depth_to_base_m, 1, "m")]];
        if (finite(size.vertical_extent_m))
            rows.push(["Height", number(size.vertical_extent_m, 0, "m")], ["Mean vertical thickness", number(size.mean_vertical_thickness_m, 0, "m")]);
        rows.push(["Volume", number(size.volume_m3, 0, "m³")], ["Cells", format("{0} cells of {1} m", size.cells, size.cell_m)]);
        if (finite(size.plan_length_m))
            rows.push(["Plan length", number(size.plan_length_m, 0, "m")], ["Plan width", number(size.plan_width_m, 0, "m")], ["Long-axis bearing", finite(size.long_axis_bearing_deg) ? number(size.long_axis_bearing_deg, 0, "°") : say("None: nearly round in plan")]);
        rows.push(["Reading", say("The size of a geophysical anomaly on the model's cells, not of an orebody; no tonnage is given.")]);
        return rows;
    }
    const depositSize = (d) => sizeRows(depositDimensions(d));
    // One piece of a shell's drawn solid (its record's solid_pieces, scene_solids.solid_pieces),
    // by its place among them.
    function pieceDimensions(pieces, k) {
        const cells = pieces.cells[k];
        return { cells, cell_m: pieces.cell_m, volume_m3: cells * pieces.cell_m ** 3, depth_to_top_m: pieces.depth_to_top_m[k], depth_to_base_m: pieces.depth_to_base_m[k],
            vertical_extent_m: pieces.vertical_extent_m[k], mean_vertical_thickness_m: pieces.mean_vertical_thickness_m[k], plan_length_m: pieces.plan_length_m[k],
            plan_width_m: pieces.plan_width_m[k], long_axis_bearing_deg: pieces.long_axis_bearing_deg[k] };
    }
    // The square of the distance from ``p`` to the triangle ``a``, ``b``, ``c``: to the nearest
    // point of it, found by the region of the triangle's plane ``p`` projects into (Ericson,
    // Real-Time Collision Detection, 2005, 5.1.5).
    function triangleDistance(a, b, c, p) {
        const sub = (u, v) => [u[0] - v[0], u[1] - v[1], u[2] - v[2]];
        const dot = (u, v) => u[0] * v[0] + u[1] * v[1] + u[2] * v[2];
        const away = (q) => { const d = sub(p, q); return dot(d, d); };
        const along = (from, step, share) => away([from[0] + step[0] * share, from[1] + step[1] * share, from[2] + step[2] * share]);
        const ab = sub(b, a), ac = sub(c, a), ap = sub(p, a), d1 = dot(ab, ap), d2 = dot(ac, ap);
        if (d1 <= 0 && d2 <= 0)
            return away(a);
        const bp = sub(p, b), d3 = dot(ab, bp), d4 = dot(ac, bp);
        if (d3 >= 0 && d4 <= d3)
            return away(b);
        const vc = d1 * d4 - d3 * d2;
        if (vc <= 0 && d1 >= 0 && d3 <= 0)
            return along(a, ab, d1 / (d1 - d3));
        const cp = sub(p, c), d5 = dot(ab, cp), d6 = dot(ac, cp);
        if (d6 >= 0 && d5 <= d6)
            return away(c);
        const vb = d5 * d2 - d1 * d6;
        if (vb <= 0 && d2 >= 0 && d6 <= 0)
            return along(a, ac, d2 / (d2 - d6));
        const va = d3 * d6 - d5 * d4;
        if (va <= 0 && d4 - d3 >= 0 && d5 - d6 >= 0)
            return along(b, sub(c, b), (d4 - d3) / ((d4 - d3) + (d5 - d6)));
        const total = va + vb + vc;
        // A triangle with no area is as near as its nearest corner.
        if (!(Math.abs(total) > 0))
            return Math.min(away(a), away(b), away(c));
        const v = vb / total, w = vc / total;
        return away([a[0] + ab[0] * v + ac[0] * w, a[1] + ab[1] * v + ac[1] * w, a[2] + ab[2] * v + ac[2] * w]);
    }
    /** The piece of a shell's drawn surface that a point on it lies on: the place among
        ``pieces`` (its record's solid_pieces) of the piece holding the triangle nearest ``point``.
        ``vertices`` (three per point) and ``point`` are in one frame and ``faces`` (three per
        triangle) run as the pieces count them; null where they do not. It reads no graphics
        state, so whatever draws the shell and finds the point under the pointer names the piece
        by it. */
    function pieceAt(vertices, faces, pieces, point) {
        const triangles = pieces.faces.reduce((sum, count) => sum + count, 0);
        if (!triangles || triangles * 3 !== faces.length || point.length < 3)
            return null;
        const corner = (index) => [vertices[3 * index], vertices[3 * index + 1], vertices[3 * index + 2]];
        let nearest = -1, distance = Infinity;
        for (let t = 0; t < triangles; t++) {
            const d = triangleDistance(corner(faces[3 * t]), corner(faces[3 * t + 1]), corner(faces[3 * t + 2]), point);
            if (d < distance) {
                distance = d;
                nearest = t;
            }
        }
        for (let k = 0, end = 0; k < pieces.faces.length; k++) {
            end += pieces.faces[k];
            if (nearest < end)
                return k;
        }
        return null;
    }
    /** A shell's details; with ``part``, one part of its run's whole shell, from the parts table;
        with ``piece``, the place of one piece of its drawn solid among its record's solid_pieces,
        picked: that piece's length, width, thickness and depth below ground first, measured on
        the model cells whose centres it encloses, as drawn inside the depth of investigation,
        then the whole shell's. */
    function bodyDetails(body, epsg, part = null, bounds = null, piece = null) {
        if (body.deposit)
            return depositDetails(body, epsg, bounds);
        if (body.coincidence)
            return coincidenceDetails(body, epsg, bounds);
        const pieces = piece != null && piece < (body.solid_pieces?.faces.length ?? 0) ? body.solid_pieces : null, size = pieces ? pieceDimensions(pieces, piece) : null;
        const calibration = body.quantity_calibration, pending = body.calibration_state === 'pending';
        const unit = pending ? (calibration?.source_unit || say('unit unknown')) : (body.unit || '');
        const rows = [["Type", quantity(body.quantity)], ["Threshold", number(body.level, 6, unit)]];
        if (pending)
            rows.push(["Intended physical unit", value(calibration?.unit)], ["Calibration", format("Pending: stored value × {0} + {1}; raw values retained", value(calibration?.calibration_scale), value(calibration?.calibration_offset))]);
        if (body.certainty)
            rows.push(["Drawn", say(body.certainty === "core" ? "The ground every member of the ensemble puts at or above the level" : "The ground any member of the ensemble puts at or above the level")]);
        if (body.planning_excluded)
            rows.push(["Status", say("Excluded from planning — diagnostic model")]);
        // A picked part's volume and top depth are among its essentials; its whole shape is in
        // a section of its own, as each part of a whole shell is.
        const shape = part ? partRows(part) : [];
        if (part)
            rows.push(...shape.filter(([label]) => label === "Volume" || label === "Top depth"));
        else if (pieces && size) {
            if (size.cells)
                rows.push(...sizeEssentials(size), ["Measured on", format("The {0} model cells of {1} m whose centres the piece encloses, as drawn inside the depth of investigation", size.cells, number(pieces.cell_m, 1))]);
            else
                rows.push(["Size", say("Not measured: the piece is thinner than a model cell and encloses no cell's centre")]);
            if (body.member_agreement)
                rows.push(["Certainty", format("All {0} ensemble inversions agree on {1} of the whole shell's volume", body.member_agreement.members, percentOf(body.member_agreement.all_members_share))]);
        }
        else {
            if (finite(body.volume_m3))
                rows.push(["Volume", number(body.volume_m3, 0, "m³")]);
            if (finite(body.depth_to_top_m))
                rows.push(["Top depth", number(body.depth_to_top_m, 1, "m")]);
            if (body.parts?.length)
                rows.push(["Components", String(body.parts.length)]);
            // The share of the shell every inversion of its model's sensitivity ensemble holds, at
            // once (the owner's decision of 3 December 2026); a part keeps it behind More, as the
            // share is the whole shell's.
            if (body.member_agreement)
                rows.push(["Certainty", format("All {0} ensemble inversions agree on {1} of its volume", body.member_agreement.members, percentOf(body.member_agreement.all_members_share))]);
        }
        // The title names the shell in words; the run's own name for it holds its model's identifier.
        const model = body.scope ? [["Model", body.scope]] : [];
        for (const [key, label] of [["fit_status", "Fit"], ["doi_state", "DOI state"]])
            if (body[key])
                model.push([label, body[key]]);
        model.push(["DOI coverage", finite(body.doi_constrained_fraction) ? number(body.doi_constrained_fraction * 100, 1, "%") : say("Unknown")], ...decisionRows(body));
        if (body.exclusion_reason)
            model.push(["Exclusion reason", body.exclusion_reason]);
        if (body.planning_use)
            model.push(["Planning", body.planning_use]);
        const drawn = body.render_method ? [["Surface", body.render_method]] : [];
        drawn.push(...surfaceRows(body.surface_smoothing));
        if (body.display_cell_m)
            drawn.push(["Display cell", `${number(body.display_cell_m, 1)} m`]);
        if (body.boundary_closure)
            drawn.push(["Surface limits", body.boundary_closure]);
        if (body.drawn_within_basis)
            drawn.push(["Drawn within", say(body.drawn_within_basis)]);
        const parts = (body.parts || []).map(p => ({ title: format("Part {0}", p.part), rows: partRows(p) }));
        // A piece's own size in full, and the run's whole shell, of which the parts are pieces of
        // its own surface, not of the solid drawn.
        const shell = [];
        if (finite(body.volume_m3))
            shell.push(["Volume", number(body.volume_m3, 0, "m³")]);
        if (finite(body.depth_to_top_m))
            shell.push(["Top depth", number(body.depth_to_top_m, 1, "m")]);
        if (body.parts?.length)
            shell.push(["Components", String(body.parts.length)]);
        const whole = pieces && size ? [...(size.cells ? [{ title: "Size and depth", open: true, rows: sizeRows(size) }] : []),
            { title: "Whole shell", open: true, rows: [...shell, ["Pieces drawn", String(pieces.faces.length)]] }] : [];
        const named = part ? ` · ${format("Part {0}", part.part)}` : pieces ? ` · ${format("Piece {0} of {1}", piece + 1, pieces.faces.length)}` : "";
        return { title: (shellName(body) || say("Model body")) + named, exploration: true, subtitle: "Inversion body", rows,
            sections: [...(body.member_agreement ? [{ title: "How certain the body is", open: true, rows: agreementRows(body.member_agreement) }] : []),
                ...(part ? [{ title: format("Part {0}", part.part), open: true, rows: shape }] : []), ...whole, { title: "Model and fit", open: true, rows: model },
                ...(drawn.length ? [{ title: "How it is drawn", open: true, rows: drawn }] : []), { title: "Location", rows: locationRows(epsg, bounds) }, ...(part || pieces ? [] : parts), ...evidenceSections(body)] };
    }
    // A magnetic shell's part beyond its depth of investigation, picked while it is drawn: the
    // shell's own details, saying which part of it was picked and how it is drawn.
    function beyondDetails(body, epsg, bounds = null) {
        const details = bodyDetails(body, epsg, null, bounds);
        details.rows.splice(2, 0, ["Drawn", format("Dotted, below the depth of investigation ({0}): the model holds the shell's level there, but the readings constrain it too weakly to draw as a body", body.beyond_doi_basis || "")]);
        return { ...details, title: `${details.title} · ${say("below the depth of investigation")}` };
    }
    function featureDetails(overlay, feature, epsg) {
        if (feature.historical_hole)
            return drillDetails(feature.historical_hole, epsg);
        if (feature.proposed_trench)
            return proposedTrenchDetails(feature.proposed_trench);
        const rows = [], attributes = feature.attributes || {};
        for (const [key, item] of Object.entries(attributes)) {
            if (key.endsWith("_raw") && Object.hasOwn(attributes, key.slice(0, -4) + "_ppm"))
                continue;
            if (key.endsWith("_ppm") && /^\s*</.test(String(attributes[key.slice(0, -4) + "_raw"] || ""))) {
                rows.push([key.replaceAll("_", " "), say("Below detection")]);
                continue;
            }
            if (item == null || item === "" || /qa_|note|source|file|path|ocr|checked|geometry|wkt/i.test(key))
                continue;
            rows.push([key.replaceAll("_", " "), typeof item === "object" ? JSON.stringify(item) : String(item)]);
        }
        if (!rows.length)
            rows.push(["Class", say(overlay.classes?.find(c => c.key === feature.cls)?.label || value(feature.cls))]);
        const location = [["CRS", `EPSG:${epsg}`]];
        if (feature.pts?.length) {
            const b = feature.pts.reduce((b, p) => [Math.min(b[0], p[0]), Math.min(b[1], p[1]), Math.max(b[2], p[0]), Math.max(b[3], p[1])], [Infinity, Infinity, -Infinity, -Infinity]);
            location.push(["Easting", `${number(b[0])}–${number(b[2])} m`], ["Northing", `${number(b[1])}–${number(b[3])} m`]);
        }
        return { title: say(feature.label || feature.attributes?.hole_id || overlay.name || "Mapped feature"), subtitle: overlay.name || "Mapped feature", rows: rows.slice(0, 8),
            sections: [...(rows.length > 8 ? [{ title: "More values", rows: rows.slice(8) }] : []), { title: "Location", rows: location }, ...evidenceSections(overlay, attributes)] };
    }
    // A dug trench: where its log places it, how deep and wide it is drawn and why, how sure its
    // position is, and every interval and attitude as logged.
    const TRENCH_KINDS = { lithology: "Lithology", alteration: "Alteration", mineralisation: "Mineralisation", vein: "Vein", structure: "Structure", zone: "Zone" };
    const TRENCH_WALLS = { left: "Left wall", right: "Right wall", both: "Both walls" };
    const STRUCTURE_TYPES = { bedding: "Bedding", foliation: "Foliation", fault: "Fault", joint: "Joint", vein: "Vein", dyke: "Dyke", contact: "Contact", undifferentiated: "Undifferentiated" };
    function trenchDimension(item) {
        const parts = [], range = item.recorded_m;
        if (range)
            parts.push(range[0] === range[1] ? format("{0} m as logged", number(range[0], 2)) : format("{0}–{1} m as logged", number(range[0], 2), number(range[1], 2)));
        if (item.default_m != null)
            parts.push(format(range ? "{0} m, the view's default, where the log records none" : "{0} m, the view's default: the log records none", number(item.default_m, 2)));
        return parts.join("; ");
    }
    function trenchDetails(trench, epsg) {
        const georeference = trench.georeference, sd = georeference.position_sd_m;
        const chainage = (row) => row.from_m === row.to_m ? `${number(row.from_m, 2)} m` : `${number(row.from_m, 2)}–${number(row.to_m, 2)} m`;
        const attitude = (row) => row.attitude ? `${row.attitude}${row.structure_type ? ` (${say(STRUCTURE_TYPES[row.structure_type] || row.structure_type)})` : ""}` : row.attitude_check ? say(row.attitude_check) : "";
        // A trench logged at one chainage has no line: its details say so in place of a length
        // and direction it does not have.
        const placed = trench.one_chainage
            ? [["Logged", format("At one chainage only ({0}–{1} m): no line can be drawn through it, so a square pit marks its logged panel", number(trench.drawn_m[0], 2), number(trench.drawn_m[1], 2))]]
            : [["Length", number(trench.length_m, 2, "m")], ["Chainage drawn", `${number(trench.drawn_m[0], 2)}–${number(trench.drawn_m[1], 2)} m`], ["Azimuth", number(trench.azimuth_deg, 1, "°")]];
        // A historical trench is placed by its centre-line, which its details name in place of a
        // log's georeference, and has no measured plane.
        const placement = trench.historical
            ? [["Placed by", georeference.basis], ["Position uncertainty", sd != null ? format("about {0} m", number(sd, 1)) : say("Not estimated")]]
            : [["Georeference", say(georeference.status === "unverified" ? "Unverified: placed by hand from its drawing" : "Measured")],
                ["Position uncertainty", sd != null ? format("about {0} m", number(sd, 1)) : say("Not estimated: the file records no check point")], ["Planes drawn", String(trench.planes)]];
        const rows = [...placed, ["Depth", trenchDimension(trench.depth)], ["Width", trenchDimension(trench.width)],
            ...placement, ["Source", trench.source], ["Layout", trench.layout]];
        const intervals = { title: format("Logged intervals ({0})", trench.intervals.length), open: true, table: {
                columns: [["kind", "Record"], ["chainage", "Chainage"], ["code", "Code"], ["name", "Name"], ["intensity", "Intensity"], ["thickness", "Thickness"], ["attitude", "Dip direction/dip"], ["wall", "Wall"], ["description", "Description"], ["source", "Source"]],
                records: trench.intervals.map(row => ({ kind: say(TRENCH_KINDS[row.kind]), chainage: chainage(row), code: row.code, name: row.name ?? "—", intensity: row.intensity ?? "—",
                    thickness: row.thickness ?? "—", attitude: attitude(row) || "—", wall: say(TRENCH_WALLS[row.wall]), description: row.description ?? "—", source: `${row.source[0]} | ${row.source[1]} | ${format("row {0}", row.source[2])}` }))
            } };
        const checks = { title: "Georeference checks", rows: georeference.checks.length ? georeference.checks.map((check) => [check.code,
                format(check.stands_for === "end" ? "{0} m from where the log places the trench's end" : check.stands_for === "start" ? "{0} m from where the log places the trench's start"
                    : "{0} m from where the log places chainage {1} m", number(check.recorded_difference_m ?? check.difference_m, 2), number(check.chainage_m, 2))]) : [["Check points", say("None")]] };
        const start = [["CRS", `EPSG:${epsg}`], ["Easting", number(trench.start[0], 1, "m")], ["Northing", number(trench.start[1], 1, "m")], ["Elevation", number(trench.start[2], 1, "m")]];
        const end = [["Easting", number(trench.end[0], 1, "m")], ["Northing", number(trench.end[1], 1, "m")]];
        const files = { title: "Files", rows: trench.files.map((file) => ["File", file]) };
        if (trench.one_chainage)
            return { title: trench.id, id: trench.id, subtitle: "Dug trench", rows, sections: [intervals, { title: "Logged panel", rows: start }, files] };
        if (trench.historical)
            return { title: trench.id, id: trench.id, subtitle: "Historical trench", rows, sections: [intervals, { title: "Start", rows: start }, { title: "End", rows: end }, files] };
        return { title: trench.id, id: trench.id, subtitle: "Dug trench", rows, sections: [intervals, checks, { title: "Start", rows: start }, { title: "End", rows: end }, files] };
    }
    function decodeId(pixel) { return pixel[0] + pixel[1] * 256 + pixel[2] * 65536; }
    // The standing note on a deposit body's, a shell's and a drill or trench design's details (the
    // owner's decision of 4 December 2026): the company reports under the JORC Code, and a body or
    // a score the pipeline draws is exploration information, never a Mineral Resource, an Ore
    // Reserve or an Exploration Target.
    const EXPLORATION_NOTE = "Exploration information, not a Mineral Resource";
    // A value's units are drawn muted after its figures, which every value and table cell of the
    // details sets in tabular figures (the page's CSS), so the figures of rows one above another
    // line up; the text read is unchanged. A unit is one of these after a figure, before the end,
    // a space or a mark, in a value that starts with a figure. A value that starts with a word is
    // a sentence, most often one quoted from the records (a hole's path basis, a grade's basis),
    // and is left whole as it was written.
    const UNITS = /(\d)(\s?)(m³|m²|km²|km|mV\/V|ohm m|SI|nT|g\/t|ppm|ppb|wt\.?%|ms|mV|%|°|m)(?=$|[\s,;:·)\]–\/-])/g;
    const FIGURE_FIRST = /^[~≈<>±+−-]?\s?\d/;
    function withUnits(parent, text) {
        if (!FIGURE_FIRST.test(text)) {
            parent.append(text);
            return;
        }
        let at = 0;
        for (const match of text.matchAll(UNITS)) {
            const start = match.index + match[1].length + match[2].length, unit = document.createElement("span");
            unit.className = "unit";
            unit.textContent = match[3];
            parent.append(text.slice(at, start), unit);
            at = start + match[3].length;
        }
        parent.append(text.slice(at));
    }
    // What a row's copy button copies: an identifier as written; a coordinate of a point (a hole's
    // collar) as its bare figures, without the thousands' commas or the unit, so it pastes into a
    // spreadsheet or a GIS as a number. A range (a box's extent) has no button.
    const IDENTIFIERS = new Set(["Body", "Model", "Drill run", "Design", "Hole-value run", "Deposit-hypotheses run", "Target", "Deposit-hypothesis body", "Deposit-body hole through it"]);
    const COORDINATES = new Set(["Easting", "Northing", "Elevation", "Local X", "Local Y"]);
    function copyText(label, text) {
        if (text === say("Unknown"))
            return null;
        if (IDENTIFIERS.has(label))
            return text;
        const figures = /^(-?[\d,]+(?:\.\d+)?)(?: m)?$/.exec(text);
        return COORDINATES.has(label) && figures ? figures[1].replaceAll(",", "") : null;
    }
    // A minimal icon button that copies ``text``; the page puts it on the clipboard and says so
    // (scene_page, SceneToast), and names it as its tooltip in the page's language.
    function copyButton(text, tip) {
        const button = document.createElement("button"), icon = document.createElement("scene-icon");
        button.type = "button";
        button.className = "icon copy";
        button.dataset.copy = text;
        button.dataset.tip = tip;
        button.setAttribute("aria-label", say(tip));
        icon.setAttribute("name", "duplicate");
        button.append(icon);
        return button;
    }
    function install(options) {
        const { canvas, scene, meshes, geoMeshes, holes, holeMesh, overlayBufs, state } = options;
        const entries = [null], keys = new Map();
        const add = (key, mesh, shown, details, priority = false) => {
            const entry = { id: entries.length, key, mesh, shown, details, priority };
            entries.push(entry);
            keys.set(key, entry);
            return entry;
        };
        meshes.forEach((mesh, i) => add(`body:${i}`, mesh, () => state().visible[i], () => bodyDetails(scene.bodies[i], scene.epsg, null, mesh.bounds)));
        for (const part of options.beyond || [])
            add(`beyond:${part.body}`, part.mesh, part.shown, () => beyondDetails(scene.bodies[part.body], scene.epsg, meshes[part.body].bounds));
        geoMeshes.forEach((mesh, i) => add(`geology:${i}`, mesh, () => state().geoVisible[i], () => ({ title: mesh.name, rows: [["Type", say("Geological surface")], ["CRS", `EPSG:${scene.epsg}`]] })));
        // A hole, and its logs, can be picked while the drill holes are shown and its area's are.
        const holeShown = (index) => state().showHoles && (index === undefined || (state().holeShown?.(index) ?? true));
        holes.forEach((hole, i) => add(`hole:${i}`, holeMesh([hole], [1, 1, 1]), () => holeShown(i), () => {
            const details = drillDetails(hole.h, scene.epsg);
            details.rows.push(['Display trajectory', hole.path_basis || say('Not displayed — collar or trajectory coordinates incomplete')]);
            if (!hole.path)
                for (const channel of hole.h.logs || [])
                    details.sections.push({ title: `${channel.label} · source intervals, spatial position unavailable`, table: {
                            columns: [['sample_id', 'Sample'], ['from_m', 'From m'], ['to_m', 'To m'], ['value', channel.unit ? format('Source value ({0})', channel.unit) : 'Source value'], ['qualifier', 'Qualifier'], ['method', 'Method'], ['source', 'Source'], ['source_sha256', 'Source SHA256'], ['source_locator', 'Source locator'], ['notes', 'Notes']], records: channel.intervals || []
                        } });
            return details;
        }, true));
        options.parts.forEach((part, i) => keys.set(`part:${i}`, { key: `part:${i}`, shown: () => state().visible[part.body], details: () => bodyDetails(scene.bodies[part.body], scene.epsg, part.p) }));
        // A dug trench is a few metres across, so it is picked before what lies around it.
        for (const trench of options.trenches || [])
            add(`trench:${trench.index}`, trench.mesh, trench.shown, () => {
                const record = scene.textured[trench.index].trench;
                return record.proposed ? proposedTrenchDetails(record.proposed) : trenchDetails(record, scene.epsg);
            }, true);
        // A piece of a shell's drawn solid (piece:<shell>:<piece>, its place among the shell's
        // solid_pieces) is made the first time it is asked for, since a licence's shells hold
        // thousands of pieces. It is shown while its shell is.
        const pieceEntries = new Map();
        function entryOf(key) {
            const known = keys.get(key), match = /^piece:(\d+):(\d+)$/.exec(key);
            if (known || !match)
                return known;
            const i = +match[1], k = +match[2], body = scene.bodies[i];
            if (!body || !(k < (body.solid_pieces?.faces.length ?? 0)))
                return undefined;
            if (!pieceEntries.has(key))
                pieceEntries.set(key, { key, shown: () => state().visible[i], details: () => bodyDetails(body, scene.epsg, null, null, k) });
            return pieceEntries.get(key);
        }
        const staticEntries = entries.slice(1), staticKeys = new Map(keys);
        // The view revision the ids were last drawn for; -1 has them drawn again at the next pick.
        let overlayMeshes = overlayBufs.slice(), intervalItems = [], revision = -1;
        function refreshEntries() {
            // Overlay and log geometry have independent lifetimes. Rebuilding their
            // registrations keeps picking IDs compact without discarding the other
            // collection or taking ownership of buffers held by the scene renderer.
            entries.length = 1;
            entries[0] = null;
            for (const entry of staticEntries)
                entries.push(entry);
            keys.clear();
            for (const [key, entry] of staticKeys)
                keys.set(key, entry);
            for (const mesh of overlayMeshes)
                add(`overlay:${mesh.ov}:${mesh.ri}`, mesh, () => state().overlayVisible[mesh.ov], () => featureDetails(scene.overlays[mesh.ov], mesh.feature, scene.epsg), true);
            for (const item of intervalItems)
                add(item.key, item.mesh, () => holeShown(item.hole), item.details, true);
            revision = -1;
            if (pinned) {
                const replacement = entryOf(pinned.key);
                if (!replacement?.shown())
                    clear();
                else {
                    pinned = replacement;
                    displayed = null;
                    show(replacement);
                }
            }
        }
        function setOverlays(items) {
            overlayMeshes = items.slice();
            refreshEntries();
        }
        function setIntervals(items) {
            if (pinned?.key.startsWith('interval:') || pinned?.key.startsWith('point:') || pinned?.key.startsWith('track:'))
                clear();
            intervalItems = items.slice();
            refreshEntries();
        }
        // Without an engine that picks for itself (``options.pick``), the features are picked by
        // their ids drawn with the page's own WebGL (``options.gl``) into a target of its own; with
        // one, no program or target is made.
        function idPicker(gl) {
            function shader(type, source) {
                const item = gl.createShader(type);
                gl.shaderSource(item, source);
                gl.compileShader(item);
                if (!gl.getShaderParameter(item, gl.COMPILE_STATUS))
                    throw Error(gl.getShaderInfoLog(item));
                return item;
            }
            const program = gl.createProgram();
            // A slice hides geometry from picking as it hides it from view.
            const tools = typeof SceneTools !== "undefined" ? SceneTools : null;
            // Drill symbols are picked where the page draws them: a widened trace, a track beside it.
            const drill = typeof SceneDrillLogs !== "undefined" ? SceneDrillLogs : null;
            gl.attachShader(program, shader(gl.VERTEX_SHADER, drill
                ? "attribute vec3 p; attribute vec3 nrm; attribute vec2 uv; uniform mat4 mvp; uniform vec3 org; uniform float vex; varying vec3 wp; " + drill.GLSL + " void main(){vec3 q=drillPlace(vec3(p.x-org.x,p.y-org.y,(p.z-org.z)*vex),nrm,uv,vex);wp=vec3(q.x,q.y,q.z/vex);gl_Position=mvp*vec4(q,1.0);}"
                : "attribute vec3 p; uniform mat4 mvp; uniform vec3 org; uniform float vex; varying vec3 wp; void main(){wp=p-org;gl_Position=mvp*vec4(p.x-org.x,p.y-org.y,(p.z-org.z)*vex,1.0);}"));
            gl.attachShader(program, shader(gl.FRAGMENT_SHADER, "precision mediump float; uniform vec3 id; varying vec3 wp; " + (drill ? "varying float vf; varying float vh; " : "") + (tools ? tools.CLIP_GLSL + " void main(){if(clipped(wp))discard;gl_FragColor=vec4(id,1.0);}" : "void main(){gl_FragColor=vec4(id,1.0);}")));
            gl.linkProgram(program);
            if (!gl.getProgramParameter(program, gl.LINK_STATUS))
                throw Error(gl.getProgramInfoLog(program));
            const position = gl.getAttribLocation(program, "p"), matrix = gl.getUniformLocation(program, "mvp"), origin = gl.getUniformLocation(program, "org"), exaggeration = gl.getUniformLocation(program, "vex"), identity = gl.getUniformLocation(program, "id");
            const clipAt = tools ? tools.clipLocations(gl, program) : null;
            const drillAt = drill ? drill.drillLocations(gl, program) : null, normal = gl.getAttribLocation(program, "nrm"), across = gl.getAttribLocation(program, "uv");
            const framebuffer = gl.createFramebuffer(), texture = gl.createTexture(), depth = gl.createRenderbuffer();
            let size = "";
            function renderIds() {
                const view = state();
                if (!view.mvp)
                    return false;
                const requested = `${canvas.width}:${canvas.height}`;
                gl.bindFramebuffer(gl.FRAMEBUFFER, framebuffer);
                if (size !== requested) {
                    gl.bindTexture(gl.TEXTURE_2D, texture);
                    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, canvas.width, canvas.height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
                    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
                    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
                    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
                    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
                    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
                    gl.bindRenderbuffer(gl.RENDERBUFFER, depth);
                    gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT16, canvas.width, canvas.height);
                    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, depth);
                    size = requested;
                    revision = -1;
                }
                if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
                    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
                    return false;
                }
                if (revision !== view.revision) {
                    gl.viewport(0, 0, canvas.width, canvas.height);
                    gl.useProgram(program);
                    gl.disable(gl.BLEND);
                    gl.disable(gl.DITHER);
                    gl.enable(gl.DEPTH_TEST);
                    gl.depthMask(true);
                    gl.clearColor(0, 0, 0, 0);
                    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
                    for (let i = 0; i < gl.getParameter(gl.MAX_VERTEX_ATTRIBS); i++)
                        gl.disableVertexAttribArray(i);
                    gl.uniformMatrix4fv(matrix, false, view.mvp);
                    gl.uniform3fv(origin, view.gpuLocal ? [0, 0, 0] : scene.origin);
                    gl.uniform1f(exaggeration, view.vexag);
                    if (clipAt)
                        tools.applyClip(gl, clipAt, view.clip);
                    if (drillAt)
                        drill.applyView(gl, drillAt, view.drill);
                    // Thin field features remain selectable through translucent model shells and drapes.
                    // Within each group the nearest visible geometry wins; hidden layers never participate.
                    for (const priority of [false, true]) {
                        if (priority)
                            gl.clear(gl.DEPTH_BUFFER_BIT);
                        for (const entry of entries.slice(1)) {
                            // A shell shown while its geometry is still loading has nothing to pick yet,
                            // and a ghost (drawn faint while another layer is isolated) is never picked.
                            if (entry.priority !== priority || !entry.shown() || !entry.mesh?.count || view.ghost?.(entry.key))
                                continue;
                            gl.depthFunc(entry.key.startsWith('interval:') || entry.key.startsWith('point:') ? gl.LEQUAL : gl.LESS);
                            const mesh = entry.mesh, id = entry.id;
                            gl.uniform3f(identity, (id & 255) / 255, ((id >> 8) & 255) / 255, ((id >> 16) & 255) / 255);
                            gl.bindBuffer(gl.ARRAY_BUFFER, mesh.vb);
                            gl.enableVertexAttribArray(position);
                            gl.vertexAttribPointer(position, 3, gl.FLOAT, false, 0, 0);
                            const placed = !!(drillAt && mesh.drill && mesh.nb && mesh.uvb && view.drill);
                            if (drillAt)
                                drill.applyMesh(gl, drillAt, mesh, placed ? view.drillStyle ?? null : null);
                            if (placed) {
                                gl.bindBuffer(gl.ARRAY_BUFFER, mesh.nb);
                                gl.enableVertexAttribArray(normal);
                                gl.vertexAttribPointer(normal, 3, gl.FLOAT, false, 0, 0);
                                gl.bindBuffer(gl.ARRAY_BUFFER, mesh.uvb);
                                gl.enableVertexAttribArray(across);
                                gl.vertexAttribPointer(across, 2, gl.FLOAT, false, 0, 0);
                            }
                            if (mesh.ib) {
                                gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, mesh.ib);
                                gl.drawElements(mesh.mode ?? gl.TRIANGLES, mesh.count, mesh.type, 0);
                            }
                            else
                                gl.drawArrays(mesh.tri ? gl.TRIANGLES : gl.LINE_STRIP, 0, mesh.count);
                            if (placed) {
                                gl.disableVertexAttribArray(normal);
                                gl.disableVertexAttribArray(across);
                            }
                        }
                    }
                    gl.depthFunc(gl.LESS);
                    revision = view.revision;
                }
                return true;
            }
            return (x, y, accept) => {
                const rect = canvas.getBoundingClientRect();
                if (x < rect.left || y < rect.top || x >= rect.right || y >= rect.bottom)
                    return null;
                const previous = gl.getParameter(gl.CURRENT_PROGRAM);
                try {
                    if (!renderIds())
                        return null;
                    const px = Math.floor((x - rect.left) * canvas.width / rect.width), py = canvas.height - 1 - Math.floor((y - rect.top) * canvas.height / rect.height);
                    const radius = Math.ceil(4 * canvas.width / rect.width), left = Math.max(0, px - radius), bottom = Math.max(0, py - radius);
                    const width = Math.min(canvas.width - 1, px + radius) - left + 1, height = Math.min(canvas.height - 1, py + radius) - bottom + 1;
                    const pixels = new Uint8Array(width * height * 4);
                    gl.readPixels(left, bottom, width, height, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
                    let best = null, distance = Infinity;
                    for (let row = 0; row < height; row++)
                        for (let col = 0; col < width; col++) {
                            const d = (left + col - px) ** 2 + (bottom + row - py) ** 2;
                            if (d > radius ** 2)
                                continue;
                            const index = 4 * (row * width + col), entry = entries[decodeId(pixels.subarray(index, index + 4))];
                            if (!entry || (accept && !accept(entry.key)))
                                continue;
                            if (!best || (entry.priority && !best.priority) || (entry.priority === best.priority && d < distance)) {
                                best = entry;
                                distance = d;
                            }
                        }
                    return best;
                }
                finally {
                    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
                    gl.useProgram(previous);
                    gl.enable(gl.DITHER);
                }
            };
        }
        const pickIds = options.pick ? null : idPicker(options.gl);
        // ``accept`` keeps to the features whose key it accepts (a shell, say), so a nearer hole
        // or outline does not win the pick.
        function pick(x, y, accept) {
            // An engine that picks for itself is asked for the nearest feature that has details,
            // passing over ghosts as the page's own picking does.
            if (options.pick) {
                const ghost = state().ghost, key = options.pick(x, y, key => keys.has(key) && !ghost?.(key) && (!accept || accept(key)));
                return key ? keys.get(key) ?? null : null;
            }
            return pickIds(x, y, accept);
        }
        const sidebar = options.sidebar || document.getElementById("panel"), overview = document.createElement("section");
        overview.id = "scene-overview";
        overview.append(...Array.from(sidebar.childNodes));
        if (!overview.childNodes.length)
            overview.textContent = say("Click a hole, body or mapped feature to see its details.");
        const panel = document.createElement("section");
        panel.id = "feature-inspector";
        panel.hidden = true;
        panel.setAttribute("aria-label", say("Feature details"));
        sidebar.append(overview, panel);
        let pinned = null, displayed = null, press = null, moved = false, moreOpen = false;
        function clear() { pinned = null; displayed = null; panel.hidden = true; overview.hidden = false; sidebar.scrollTop = 0; canvas.style.cursor = ""; if (options.onClose)
            options.onClose(); }
        function show(entry, reopen = true) {
            if (!entry) {
                clear();
                return;
            }
            if (displayed === entry.key)
                return;
            pinned = entry;
            // The reader's More stays as they left it from one feature to the next (and a
            // feature with nothing behind More leaves it as it was).
            moreOpen = panel.querySelector(":scope > details.more")?.open ?? moreOpen;
            displayed = entry.key;
            panel.dataset.feature = entry.key;
            panel.dataset.pinned = "true";
            panel.replaceChildren();
            panel.setAttribute("aria-label", say("Feature details"));
            panel.hidden = false;
            overview.hidden = true;
            const content = entry.details(), header = document.createElement("header"), heading = document.createElement("h2");
            header.className = "inspection-header";
            heading.textContent = value(content.title);
            header.append(heading);
            panel.append(header);
            if (content.id)
                heading.append(copyButton(content.id, "Copy the identifier"));
            if (content.subtitle) {
                const subtitle = document.createElement("div");
                subtitle.className = "note";
                subtitle.textContent = say(value(content.subtitle));
                header.append(subtitle);
            }
            const close = document.createElement("button");
            close.type = "button";
            close.textContent = say("Back");
            close.setAttribute("aria-label", say("Back to overview"));
            close.addEventListener("click", clear);
            header.append(close);
            if (content.exploration) {
                const note = document.createElement("div"), mark = document.createElement("scene-icon"), words = document.createElement("span");
                note.className = "callout";
                note.setAttribute("role", "note");
                mark.setAttribute("name", "info-sign");
                words.textContent = say(EXPLORATION_NOTE);
                note.append(mark, words);
                panel.append(note);
            }
            // What the page offers to do with the feature (isolating a shell), under its heading.
            const actions = options.actions?.(entry.key) || [];
            if (actions.length) {
                const row = document.createElement("div");
                row.className = "actions";
                for (const action of actions) {
                    const button = document.createElement("button");
                    button.type = "button";
                    button.textContent = say(action.label);
                    button.addEventListener("click", action.run);
                    row.append(button);
                }
                panel.append(row);
            }
            function rows(items, parent) {
                const list = document.createElement("dl");
                for (const [label, item, extra] of items) {
                    const term = document.createElement("dt"), detail = document.createElement("dd"), text = value(item);
                    term.textContent = say(value(label));
                    if (extra?.tag) {
                        const tag = document.createElement("span");
                        tag.className = "tag";
                        tag.textContent = extra.tag;
                        detail.append(tag, " ");
                    }
                    if (extra?.swatch && /^#[0-9a-f]{6}$/i.test(extra.swatch)) {
                        const swatch = document.createElement("span");
                        swatch.className = "sw dot";
                        swatch.style.background = extra.swatch;
                        detail.append(swatch);
                    }
                    withUnits(detail, text);
                    const copied = copyText(label, text);
                    if (copied)
                        detail.append(copyButton(copied, COORDINATES.has(label) ? "Copy the coordinate" : "Copy the identifier"));
                    list.append(term, detail);
                }
                parent.append(list);
            }
            rows(content.rows, panel);
            for (const link of content.links || []) {
                const url = safeLink(link.url);
                if (!url)
                    continue;
                const anchor = document.createElement('a');
                anchor.href = url;
                anchor.textContent = say(link.label);
                anchor.target = '_blank';
                anchor.rel = 'noopener';
                anchor.className = 'link';
                panel.append(anchor);
            }
            // A feature's rows are its essentials; its sections are all behind one More, closed
            // until the reader opens it, each section keeping its own open or closed state.
            const sections = content.sections || [], more = document.createElement("details"), opener = document.createElement("summary");
            more.className = "more";
            more.open = moreOpen;
            opener.textContent = say("More");
            more.append(opener);
            if (sections.length)
                panel.append(more);
            for (const section of sections) {
                const box = document.createElement("details"), summary = document.createElement("summary");
                summary.textContent = say(value(section.title));
                box.open = !!section.open;
                box.append(summary);
                if (section.rows)
                    rows(section.rows, box);
                if (section.table) {
                    const scroller = document.createElement("div"), table = document.createElement("table"), head = document.createElement("thead"), header = document.createElement("tr"), body = document.createElement("tbody");
                    scroller.className = "inspection-table";
                    scroller.tabIndex = 0;
                    for (const [, label] of section.table.columns) {
                        const cell = document.createElement("th");
                        cell.textContent = say(value(label));
                        header.append(cell);
                    }
                    head.append(header);
                    table.append(head, body);
                    for (const record of section.table.records) {
                        const row = document.createElement("tr");
                        for (const [key] of section.table.columns) {
                            const cell = document.createElement("td");
                            cell.dataset.field = key;
                            if (key === 'notes' && record[key] != null && record[key] !== '') {
                                const expanded = document.createElement('details'), summary = document.createElement('summary'), text = document.createElement('div');
                                summary.textContent = say('Show source notes');
                                text.textContent = String(record[key]);
                                expanded.append(summary, text);
                                cell.append(expanded);
                            }
                            else
                                withUnits(cell, value(record[key]));
                            if (key === "description")
                                cell.className = "description";
                            row.append(cell);
                        }
                        body.append(row);
                    }
                    scroller.append(table);
                    box.append(scroller);
                }
                more.append(box);
            }
            sidebar.scrollTop = 0;
            if (!reopen)
                return;
            if (options.onOpen)
                options.onOpen();
            else
                sidebar.hidden = false;
        }
        function fromLabel(event) { const label = event.target.closest?.("[data-inspect]"); return label ? keys.get(label.dataset.inspect) : null; }
        document.addEventListener("pointermove", event => {
            if (press && Math.hypot(event.clientX - press.x, event.clientY - press.y) > 4)
                moved = true;
        });
        document.addEventListener("pointerdown", event => { if (event.button === 0 && (event.target === canvas || fromLabel(event))) {
            press = { x: event.clientX, y: event.clientY };
            moved = false;
        } });
        document.addEventListener("pointerup", () => { press = null; });
        document.addEventListener("pointercancel", () => { press = null; moved = true; });
        document.addEventListener("click", event => {
            if (options.active && !options.active())
                return;
            const label = fromLabel(event);
            if (event.target !== canvas && !label)
                return;
            if (moved) {
                moved = false;
                return;
            }
            let entry = label || pick(event.clientX, event.clientY);
            // A shell drawn in pieces opens the piece under the pointer, where the page finds it.
            if (entry && !label && options.narrow)
                entry = entryOf(options.narrow(entry.key, event.clientX, event.clientY) ?? "") ?? entry;
            if (entry?.shown())
                show(entry);
            else
                clear();
        });
        window.addEventListener("keydown", event => { if (event.key === "Escape")
            clear(); });
        window.addEventListener("blur", () => { press = null; moved = false; });
        setIntervals(options.intervals || []);
        // Open details follow the page into another language, and the panel's name for a screen
        // reader with them, whether or not a feature is shown in it.
        if (typeof SceneI18n !== "undefined")
            SceneI18n.onChange(() => { panel.setAttribute("aria-label", say("Feature details")); if (pinned) {
                displayed = null;
                show(pinned, false);
            } });
        return { inspect: (key) => { const entry = entryOf(key); if (entry?.shown())
                show(entry); }, changed: () => { if (pinned && !pinned.shown())
                clear(); }, pick, setIntervals, setOverlays,
            // The open details again, after what they offer to do has changed.
            refresh: () => { if (pinned) {
                displayed = null;
                show(pinned, false);
            } } };
    }
    function safeLink(value) {
        if (typeof value !== 'string' || !value.trim() || /[\x00-\x20\\]/.test(value))
            return null;
        if (/^[a-z][a-z0-9+.-]*:/i.test(value) && !/^https?:\/\//i.test(value))
            return null;
        if (value.startsWith('//'))
            return null;
        return value;
    }
    const depositSource = (deposit) => say(DEPOSIT_SOURCES[deposit.method] || deposit.method);
    return { drillDetails, historicalDetails, bodyDetails, beyondDetails, depositEssentials, pieceAt, featureDetails, proposedTrenchDetails, trenchDetails, trenchDimension, vertexBounds, decodeId, value, safeLink, shellName, levelGroup, depositLabel, depositSource, SHORT_MODEL_NAMES, EVIDENCE_WORDS, FILL_NAMES, TIER_TAGS, TIER_KEYS, TRENCH_CLASSES, install };
})();
