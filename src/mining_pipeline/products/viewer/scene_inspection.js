// scene_inspection.js is generated from scene_inspection.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
const SceneInspection = (() => {
    // Details are built when they are shown, so their fixed words are in the page's language then.
    const say = SceneI18n.t, format = SceneI18n.format;
    const finite = (value) => typeof value === "number" && Number.isFinite(value);
    const number = (value, digits = 1, unit = "") => finite(value) ? `${value.toLocaleString("en-US", { maximumFractionDigits: digits })}${unit ? " " + unit : ""}` : say("Unknown");
    const value = (item) => item == null || item === "" ? say("Unknown") : String(item);
    const interval = (row) => finite(row.from_m) && finite(row.to_m) ? `${number(row.from_m)}–${number(row.to_m)} m` : say("Unknown");
    const QUANTITY_NAMES = { susceptibility: "Magnetic susceptibility", mvi_amplitude: "Magnetisation amplitude (MVI)", chargeability: "Chargeability", resistivity: "Resistivity", conductivity: "Conductivity" };
    const quantity = (name) => { const known = QUANTITY_NAMES[String(name || "").toLowerCase()]; return known ? say(known) : value(name).replaceAll("_", " "); };
    // The stage of the inversion that made an MVI model. Its file keeps the sparse spherical
    // stage's name whichever stage made it (audit of 13cc647d, MAG-08), so every name of an
    // amplitude shell says the stage, and a page that does not record it says so.
    const MVI_STAGE_NAMES = { smooth_cartesian: "smooth Cartesian", sparse_spherical: "sparse spherical" };
    const mviStage = (body) => say(MVI_STAGE_NAMES[String(body.model_stage || "")] ?? "stage not recorded");
    // A shell's quantity as its names give it: a magnetisation amplitude with its MVI stage.
    const shellQuantity = (body) => String(body.quantity || "").toLowerCase() === "mvi_amplitude" ? format("Magnetisation amplitude (MVI, {0})", mviStage(body)) : quantity(body.quantity);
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
    // A body a deposit-hypotheses run ranked: its rank in its area, its name, its leading deposit
    // model and that model's relative weight; barren ground's weight after it where the run ranks
    // barren ground first (the owner's decision of 3 December 2026: the candidate first).
    function depositName(deposit) {
        const lead = deposit.leading, model = lead ? `${say(lead.label)} · ${format("weight {0}", lead.relative_weight.toFixed(2))}` : say("no deposit model ranked");
        if (barrenFirst(deposit) && finite(deposit.barren_weight))
            return `#${deposit.rank} ${bodyName(deposit)} · ${model} · ${format("barren ground first, weight {0}", deposit.barren_weight.toFixed(2))}`;
        return `#${deposit.rank} ${bodyName(deposit)} · ${model}`;
    }
    // What the view calls a deposit body: a magnetic body in words
    // (target_table.magnetic_body_words), in the reader's language; any other by its id.
    function bodyName(deposit) { return deposit.name ? say(deposit.name) : deposit.body; }
    // A deposit model's short name is the one its scene carries (``short_label``, written from
    // products/model_names.SHORT_NAMES, which the packages name it by too): the catalogue's full
    // name is a sentence that no label at licence scale has room for, and stays on the label's
    // hover and in the body's details. A page written before 12 December 2026 carries none, and
    // reads it here, from a copy of that table which tests/test_model_names.py holds equal to it.
    const EARLIER_SHORT_NAMES = {
        porphyry_cu_mo: "Porphyry Cu-Mo", porphyry_mo: "Porphyry Mo", buried_intrusion: "Buried intrusion",
        cu_au_skarn: "Cu skarn", fe_zn_skarn: "Fe-Zn skarn", polymetallic_vein: "Polymetallic vein",
        epithermal_ag_au: "Epithermal Ag-Au", greisen: "Greisen Sn-W", intrusion_related_gold: "Intrusion-related Au",
        cu_zn_vms: "Cu-Zn VMS", pyritic_silicified_replacement: "Pyritic replacement", barren_lithology: "Barren rock",
    };
    // A body's leading deposit model by its short name, in the reader's language.
    function shortName(deposit) {
        const lead = deposit.leading;
        return lead ? say(lead.short_label ?? EARLIER_SHORT_NAMES[lead.model] ?? lead.label) : say("no deposit model ranked");
    }
    // The bands of evidence a body's label names (Kass and Raftery's 1995 categories for a Bayes
    // factor, a convention on the support ratio, which is not one). A page written before
    // 30 November 2026 records barren ground ranked first as a band of its own, which no label
    // names: its details say it.
    const LABEL_BANDS = new Set(["weak", "positive", "strong", "very strong"]);
    /** A body's label in the scene, the one place its form is made: its rank in its area, its
        leading deposit model's short name, then that model's weighted support ratio against barren ground
        as the packages print it and its band of evidence, "#1 Polymetallic vein · SR 47
        (strong)". The candidate is named first on every body, so a body reads by what it may
        hold (the owner's decisions of 3 December 2026), and every body says how strong its
        evidence is in the number the drill, trench and line packages give, so a label never
        reads as a target's on evidence too weak to glow (the owner's decisions of 4 December
        2026; the consistency audit of 7 December 2026, F02). The models' weights and whether its
        run ranks barren ground first are in its details and on its hover. A body outside every
        detail area is ranked among those bodies alone (deposit_bands.ranked_bodies), so its
        rank says so, "#9 outside the areas · Polymetallic vein · …", lest it read as the #9 of
        an area (the owner's decision of 14 December 2026); the ranked list and its details name
        the same group. ``named``: the body's name follows its rank, as the layer tree and its
        details give it (depositName), where another body's label would read the same
        (namedDeposits). */
    function depositLabel(deposit, named = false) {
        const lead = deposit.leading, short = shortName(deposit);
        const rank = deposit.area ? `#${deposit.rank}` : `${format("#{0} outside the areas", deposit.rank)} ·`;
        const head = named ? `${rank} ${bodyName(deposit)} ·` : rank;
        if (!lead)
            return `${head} ${short}`;
        const band = deposit.glow ?? deposit.evidence ?? "", factor = lead.factor_text || number(lead.support_ratio_vs_barren, 1);
        return `${head} ${short} · SR ${factor}${LABEL_BANDS.has(band) ? ` (${say(band)})` : ""}`;
    }
    /** The pieces of a deposit body's label (depositLabel) that name a term of the glossary,
        each with the term its data names: the leading deposit model by its key and the band of
        evidence by its name, so a label links its words by what they are rather than by how
        they read. */
    function depositLabelTerms(deposit) {
        const lead = deposit.leading, band = deposit.glow ?? deposit.evidence ?? "";
        if (!lead)
            return [];
        return [[shortName(deposit), SceneGlossary.byRef("deposit_model", lead.model)],
            ...(LABEL_BANDS.has(band) ? [[say(band), SceneGlossary.byRef("evidence_band", band)]] : [])];
    }
    /** The places in ``deposits`` (one for each body, undefined where it is no deposit body) of
        the bodies whose labels would read the same as another's, which depositLabel therefore
        names. Bodies of equal evidence share a rank (scene_deposits.OPENING_RULE), so a run's
        magnetic bodies of one leading model and one support ratio carry one label otherwise:
        Nudengiin Khar's six bodies ranked 12 with SR 0.81 among them. */
    function namedDeposits(deposits) {
        const places = new Map();
        deposits.forEach((deposit, i) => { if (deposit) {
            const label = depositLabel(deposit);
            places.set(label, [...(places.get(label) ?? []), i]);
        } });
        return new Set([...places.values()].filter(list => list.length > 1).flat());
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
        return `${shellQuantity(body)} ≥ ${levelText(body)}${tag ? ` (${tag})` : ""}`;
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
            .filter(([key]) => hole[key] != null && hole[key] !== '').map(([key, label]) => [label, say(value(hole[key]))]);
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
                rows.push([label, typeof record[key] === 'object' ? JSON.stringify(record[key], null, 2) : say(String(record[key]))]);
        }
        return rows.length ? [{ title: 'Source and qualification', rows }] : [];
    }
    // A hole a drill calculation designed: how it ranks, what its hole-value run makes of it and
    // what the calculation predicts along it, each interval along the hole and below its collar.
    // Its class is its hole-value run's at the run's base rate of record; a hole no run values is
    // not classed. The layer tree, the legend and the hover card name it the same way.
    const PROPOSED_CLASSES = { resource: "Resource hole", exploration: "Exploration hole",
        "not worth drilling": "Not worth drilling", unclassed: "Not classed" };
    const proposedClass = (p) => p?.hole_class || "unclassed";
    /** A colour the pipeline records as "#rrggbb", as the view's colour; null where it is none. */
    function hexColour(hex) {
        return hex && /^#[0-9a-f]{6}$/i.test(hex) ? [1, 3, 5].map(k => parseInt(hex.slice(k, k + 2), 16) / 255) : null;
    }
    /** A proposed hole's colour: the one its drill package draws it in, by its place in its run's
        programme (``package_colour``), so a hole reads alike in the view and on the package's
        pages; ``planned``, the one planned colour, where a scene written before 7 December 2026
        records none. */
    const proposedColour = (p, planned) => hexColour(p?.package_colour) ?? planned;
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
    // A hole or trench kept though no site met the collar slope limit and the vehicle reach, or a
    // deposit-body hole kept though no design met a limit of the hole (its length, the rigs, the
    // separation from other holes), carries an asterisk after its id, which the footnote its run
    // wrote explains. Its flag names what its collar breaks first, then the hole's limits.
    const SITE_FLAGS = { "too steep": "Too steep for a rig", unreachable: "No vehicle reaches it" };
    const marked = (id, flag) => flag ? `${id}*` : id;
    // A design's field identifier beside its drill run: a design numbers its holes and trenches
    // within itself, so its name alone may stand for another design's hole or trench.
    const fieldRows = (id) => id ? [["Field id", id]] : [];
    function siteRows(site) {
        const rows = [];
        if (finite(site.terrain_slope_deg))
            rows.push(["Collar slope", number(site.terrain_slope_deg, 1, "°")]);
        if (finite(site.route_length_m))
            rows.push(["Vehicle route", format("{0} m over the ground from outside the licence or a declared track", number(site.route_length_m, 0))]);
        if (!site.site_flag)
            return rows;
        const words = site.site_flag.split("; "), limits = words.filter(word => !(word in SITE_FLAGS));
        const sited = words.filter(word => word in SITE_FLAGS);
        if (sited.length)
            rows.push(["Site", sited.map(word => say(SITE_FLAGS[word])).join("; ")]);
        if (limits.length)
            rows.push(["Beyond the hole's limits", limits.map(word => say(word)).join("; ")]);
        if (site.site_note)
            rows.push(["Note", say(site.site_note)]);
        return rows;
    }
    const INTERVAL_KINDS = { "deposit body": "Deposit body", "target zone": "Target zone", "target ground": "Target ground", rock: "Predicted rock", grade: "Grade" };
    const usd = (amount) => finite(amount) ? `USD ${Math.round(amount).toLocaleString("en-US")}` : say("Unknown");
    const fraction = (share) => finite(share) ? share.toFixed(2) : say("Unknown");
    const percent = (range) => range && range.length === 2 ? `${Math.round(100 * range[0])}–${Math.round(100 * range[1])}%` : say("Unknown");
    function expected(row) {
        if (row.kind === "deposit body")
            return format("{0}: {1}, support ratio {2} against barren ground", row.body ?? "", say(row.model ?? "None"), number(row.support_ratio, 1));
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
        // The share of the stretch expected above the cutoff and its least likely bin, not the
        // chance that the whole stretch lies above it, which the bins' chances do not give.
        return format("{0} > {1} {2}: expected share {3} of the length, least likely bin {4}; expected {5} {2}", row.element, row.cutoff, row.unit, fraction(row.expected_share), fraction(row.probability_min), number(row.expected_grade, 3));
    }
    // Where a collar's recorded elevation stands against the ground the view draws there (the
    // audit's DEM-04): the drawn ground's height, the recorded elevation less it, and how the
    // terrain there was read. The recorded elevation is the collar's; the drawn ground is a
    // picture of the terrain between its grid's nodes, which on a slope can stand metres above
    // or below a collar, and neither is moved to meet the other.
    function groundRows(hole, ground) {
        if (!ground || hole.coordinate_mode === "local_hole" || !finite(hole.e) || !finite(hole.n))
            return [];
        const drawn = ground(hole.e, hole.n);
        if (!drawn)
            return [["Drawn ground", say("None: the collar lies beyond the terrain grid")]];
        if (!drawn.drawn || drawn.filled)
            return [["Drawn ground", say("Not drawn here: the terrain does not cover this cell")]];
        const rows = [["Drawn ground", number(drawn.z, 2, "m")]];
        if (finite(hole.z)) {
            const apart = hole.z - drawn.z;
            rows.push(["Recorded elevation less the drawn ground", `${apart > 0 ? "+" : ""}${number(apart, 2, "m")}`]);
        }
        rows.push(["Terrain at the collar", say(drawn.interpolated ? "Read between DEM cells (bilinear)" : "DEM cell values")]);
        return rows;
    }
    function proposalDetails(hole, epsg, ground) {
        const p = hole.proposal, tier = p.tier || "target";
        const rows = [["Area", hole.area ? say(hole.area) : say("Licence-wide")], ["Tier", say(TIER_NAMES[tier] || TIER_NAMES.target)],
            ["Rank", format(p.rank_basis === "value" ? "{0} of {1}, by the value of its information less its cost" : "{0} of {1}, in its drill programme's order", p.rank, p.drawn)],
            ["Class", p.hole_class ? say(PROPOSED_CLASSES[p.hole_class]) : say(p.value_run ? "Not valued by its hole-value run" : "Not classed: no hole-value run")]];
        if (p.hole_class) {
            rows.push(["Value of information", format("{0} ± {1} (standard error)", usd(p.value_of_information_usd), usd(p.value_of_information_se_usd))], ["Cost", usd(p.hole_cost_usd)], ["Net value", usd(p.net_value_of_information_usd)]);
            if (p.base_rate)
                rows.push(["Valued at", say(BASE_RATES[p.base_rate] ?? p.base_rate)]);
        }
        rows.push(["Hit fraction", finite(p.deviated_hit_fraction) ? format("{0} on the planned path; {1} over its deviated paths", fraction(p.hit_fraction), fraction(p.deviated_hit_fraction)) : fraction(p.hit_fraction)]);
        if (p.information_target)
            rows.push(["Target tested", say(p.information_target)]);
        rows.push(["Azimuth", number(hole.azimuth_deg, 1, "°")], ["Dip", number(hole.dip_deg, 1, "°")], ["Planned length", number(hole.depth_m, 1, "m")]);
        rows.push(...siteRows(p));
        const intervals = { title: "Predicted intervals", open: true, table: {
                columns: [["kind", "Interval"], ["along", "Along the hole"], ["vertical", "Vertical depth"], ["expected", "Expected"], ["named", "Model class"]],
                records: p.intervals.map(row => ({ kind: say(INTERVAL_KINDS[row.kind]), along: `${number(row.from_m)}–${number(row.to_m)} m`,
                    vertical: `${number(row.vertical_from_m)}–${number(row.vertical_to_m)} m`, expected: expected(row), named: row.rock ?? row.region_id ?? row.element ?? "" }))
            } };
        const runs = [["Drill run", p.drill_run], ...fieldRows(p.field_id), ["Design", p.design_id], [tier === "target" ? "Target volume" : "Ground tested", p.region_id],
            ["Candidate", say(p.candidate === "programme" ? "Programme hole" : "Pareto-optimal option")]];
        if (p.value_run)
            runs.push(["Hole-value run", p.value_run]);
        if (finite(p.hole_value_rank))
            runs.push(["Hole-value rank", format("{0} of {1} candidates", p.hole_value_rank, p.candidates)]);
        const collar = [["CRS", `EPSG:${epsg}`], ["Easting", number(hole.e, 2)], ["Northing", number(hole.n, 2)], ["Elevation", number(hole.z, 2, "m")], ...groundRows(hole, ground), ...drillBasis(hole)];
        return { title: marked(hole.id, p.site_flag), id: hole.id, exploration: true, subtitle: tier === "target" ? "Proposed drill hole" : "Proposed drill hole: not a target", rows,
            sections: [...baseRateSections(p.at_base_rates, PROPOSED_CLASSES), ...bodySections(p), intervals, ...crossingSections(hole), { title: "Runs", rows: runs }, { title: "Collar details", rows: collar }] };
    }
    // A hole's or trench's class and values at each published base rate its hole-value run valued
    // it at, as the drill and trench packages give both; its class of record is at one of them.
    function baseRateSections(rated, classes) {
        if (!rated?.length)
            return [];
        return [{ title: "At each base rate", open: true, table: { columns: [["rate", "Base rate"], ["kind", "Class"], ["value", "Value of information"], ["net", "Net value"]],
                    records: rated.map(r => ({ rate: say(BASE_RATES[r.rate] ?? r.rate), kind: say(classes[r.class] ?? r.class), value: usd(r.value_of_information_usd),
                        net: finite(r.net_value_of_information_usd) ? usd(r.net_value_of_information_usd) : say("No cost declared") })) } }];
    }
    // The deposit-hypothesis body a deposit-body hole is aimed through: which body, how its run
    // ranks it, how strongly its evidence favours its leading model, and where the hole runs
    // through it and through other bodies.
    function bodySections(p) {
        const b = p.deposit_body;
        if (!b)
            return [];
        const rows = [["Body", b.body ?? say("Unknown")], ["Area", b.area ? say(b.area) : say("Outside the detail areas")],
            ["Rank", format("{0} of {1} in its area, by its leading deposit model's weighted support ratio against barren ground", b.rank ?? "", b.ranked ?? "")],
            ["Leading deposit model", b.model_label ? say(b.model_label) : say("None")],
            ["Weighted support ratio against barren ground", number(b.support_ratio, 1)]];
        if (b.band)
            rows.push(["Evidence (Kass and Raftery, 1995)", evidenceWords(b.band)]);
        if (b.flag)
            rows.push(["Flag", say(b.flag)]);
        rows.push(["Through the body", format("{0}–{1} m along the hole, {2} m inside", number(b.from_m), number(b.to_m), number(b.metres))]);
        if (finite(b.crossing_share))
            rows.push(["Share of its deviated paths through the body", fraction(b.crossing_share)]);
        rows.push(["Deposit-hypothesis body", b.target ?? ""]);
        const sections = [{ title: "Deposit body tested", open: true, rows }];
        if (b.crossed.length)
            sections.push({ title: "Other bodies crossed", open: true, table: {
                    columns: [["interval", "Downhole depth"], ["body", "Body"], ["model", "Leading deposit model"], ["band", "Evidence (Kass and Raftery, 1995)"]],
                    records: b.crossed.map(c => ({ interval: interval(c), body: c.body, model: c.model ? say(c.model) : say("None"), band: evidenceWords(c.band) }))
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
    // about its body against its cost; one without a declared trench price cannot be classed, and
    // a further trench along the body's strike is valued with the body's first.
    const TRENCH_CLASSES = { "exploration trench": "Exploration trench", "not worth digging": "Not worth digging",
        "not costed": "Not costed: no trench price declared", "continuity trench": "Continuity trench: its body is valued with its first trench" };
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
        const along = t.ground_trenches ?? [], further = finite(t.ground_trench) && t.ground_trench > 1;
        if (finite(t.programme_rank))
            rows.push(["Rank", further ? format("{0} of {1}, by what it adds to its ground's trenches chosen before it", t.programme_rank, t.drawn)
                    : format("{0} of {1}, by what it would settle", t.programme_rank, t.drawn)]);
        // A ground with a strike may have several trenches laid along it, named after its first.
        if (finite(t.ground_trench) && along.length > 1)
            rows.push(["Along strike", further
                    ? format("Trench {0} of {1} along the strike of {2}, {3} m from {4}", t.ground_trench, along.length, t.region_id, number(t.along_strike_m, 0), t.first_trench ?? along[0])
                    : format("The first of {0} trenches along the strike of {1}: {2}", along.length, t.region_id, along.join(", "))]);
        if (t.families?.length)
            rows.push(["Evidence agreeing", t.families.map(family => say(EVIDENCE_FAMILIES[family] || family)).join("; ")]);
        rows.push(["Length", number(t.length_m, 0, "m")], ["Azimuth", number(t.azimuth_deg, 0, "°")]);
        if (finite(t.strike_deg))
            rows.push(["Strike", format("{0}° ({1})", Math.round(t.strike_deg), say(STRIKE_SOURCES[t.strike_source || ""] || value(t.strike_source)))]);
        if (finite(t.trench_m)) {
            rows.push(["Dug as", trenchDug(t)], ["Volume to dig", number(t.volume_m3, 0, "m³")], ["Channel samples", value(t.samples)], ["Cost", finite(t.cost_usd) ? usd(t.cost_usd) : say("No cost declared")], ["Information", format("{0} ± {1} nats about the competing interpretations", number(t.information_gain_nats, 3), number(t.information_gain_se_nats, 3))]);
            if (further)
                rows.push(["Added information", format("{0} ± {1} nats beyond its ground's trenches chosen before it", number(t.added_information_nats, 3), number(t.added_information_se_nats, 3))]);
        }
        rows.push(["Expected target", format("{0} m, P10–P90 {1}–{2} m", number(t.expected_target_m), number(t.target_m_p10, 0), number(t.target_m_p90, 0))], ["Share crossing target", fraction(t.crossing_fraction)], ["Steepest ground", number(t.slope_max_deg, 0, "°")], ...siteRows(t));
        const runs = [["Drill run", t.run], ...fieldRows(t.field_id), ["Design", t.design_id]];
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
        return { title: marked(t.id, t.site_flag), id: t.id, exploration: true, subtitle, rows: [...drawn, ...rows],
            sections: [...(body ? baseRateSections(t.at_base_rates, TRENCH_CLASSES) : []), ...trenchBodySections(t), { title: "Runs", rows: runs }] };
    }
    // The deposit-hypothesis body a deposit-body trench is laid across, named as a deposit-body
    // hole's details name the body it is aimed through.
    function trenchBodySections(t) {
        if (t.ground_kind !== "deposit body")
            return [];
        const rows = [["Body", t.body_id ?? say("Unknown")]];
        if (finite(t.body_area_rank))
            rows.push(["Rank", format("{0} of {1} in its area, by its leading deposit model's weighted support ratio against barren ground", t.body_area_rank, t.body_area_ranked ?? "")]);
        rows.push(["Leading deposit model", t.body_model_label ? say(t.body_model_label) : say("None")], ["Weighted support ratio against barren ground", number(t.body_support_ratio, 1)]);
        if (t.body_band)
            rows.push(["Evidence (Kass and Raftery, 1995)", evidenceWords(t.body_band)]);
        if (t.body_flag)
            rows.push(["Flag", say(t.body_flag)]);
        rows.push(["Across the body", format("{0} m dug or pitted across its own cells", number(t.body_m, 0))]);
        if (t.body_hole)
            rows.push(["Deposit-body hole through it", t.body_hole]);
        rows.push(["Deposit-hypothesis body", t.body_target ?? ""]);
        return [{ title: "Deposit body tested", open: true, rows }];
    }
    function drillDetails(hole, epsg, ground) {
        if (hole.proposal)
            return proposalDetails(hole, epsg, ground);
        const proposed = hole.kind === "proposed", history = proposed ? null : historicalDetails(hole.historical);
        const local = hole.coordinate_mode === 'local_hole';
        const depth = hole.collar_only ? say("Never recorded") : number(hole.depth_m, 1, "m");
        const rows = [[local ? 'Logged display extent' : 'Depth', depth], [local ? 'Local X' : 'Easting', number(hole.e, 2)], [local ? 'Local Y' : 'Northing', number(hole.n, 2)]];
        if (local)
            rows.push(['Spatial basis', say('Illustrative local metres; no authoritative collar or licence alignment')], ['Display extent basis', say('Recorded log coverage, not an end-of-hole declaration')]);
        rows.push(...drillBasis(hole));
        if (proposed)
            rows.push(["Azimuth", number(hole.azimuth_deg, 1, "°")], ["Dip", number(hole.dip_deg, 1, "°")]);
        if (history)
            rows.push(...history.rows);
        const collar = [["CRS", local ? say('LOCAL metres — CRS unknown') : `EPSG:${epsg}`], [local ? 'Relative Z (not RL)' : 'Elevation', number(hole.z, 2, "m")]];
        if (local)
            collar.push(['Elevation basis', say(hole.elevation_basis) || say('Relative origin; RL and vertical datum unknown')]);
        collar.push(...groundRows(hole, ground));
        if (!proposed)
            collar.push(["Azimuth", number(hole.azimuth_deg, 1, "°")], ["Dip", number(hole.dip_deg, 1, "°")]);
        if (proposed && finite(hole.z) && finite(hole.z1))
            collar.push(["Vertical depth", number(hole.z - hole.z1, 1, "m")]);
        const register = hole.historical?.register || {};
        for (const [key, label] of [["year", "Year"], ["area", "Area"], ["occurrence", "Occurrence"], ["profile", "Line"], ["picket", "Station"]])
            if (register[key] != null && register[key] !== "")
                collar.push([label, value(register[key])]);
        return { title: hole.id || say("Drill hole"), ...(hole.id ? { id: hole.id } : {}), exploration: proposed, subtitle: proposed ? "Proposed · Planned drill hole" : hole.kind === 'current' ? 'Current drill hole' : "Historical drill hole", rows,
            sections: [...crossingSections(hole), ...(history?.sections || []), { title: "Collar details", rows: collar }, ...evidenceSections(hole)] };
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
    // The share of full opacity the view draws a model's cells beyond its judged depth of
    // investigation at (the scene document's ``faint``), set when the details are installed.
    let faintBeyond = 0.3;
    // Whether the page draws the bodies as their cells (Show bodies as blocks), set when the details
    // are installed.
    let drawnAsBlocks = () => false;
    // How the view draws a shell or body: as the surface where its model crosses its level
    // between the cell centres (the owner's decision of 10 December 2026), or as the model cells
    // it holds, as inverted, while the reader asks for blocks; those beyond its model's judged
    // depth of investigation faint (the owner's decisions of 9 December 2026).
    function cellRows(body) {
        const mask = body.cell_mask;
        if (!mask)
            return [];
        const drawn = body.surface && !drawnAsBlocks()
            ? format("The surface where its model crosses its level between the centres of its cells of {0} m; nothing smoothed", number(mask.cell, 1))
            : format("Its model's cells of {0} m, as inverted; none smoothed", number(mask.cell, 1));
        const rows = [["Drawn as", drawn]];
        if (finite(body.inside_doi_fraction))
            rows.push(["Inside the depth of investigation", body.inside_doi_basis
                    ? format("{0} of its cells, by {1}", percentOf(body.inside_doi_fraction), say(body.inside_doi_basis)) : format("{0} of its cells", percentOf(body.inside_doi_fraction))]);
        if (mask.beyond)
            rows.push(["Beyond the depth of investigation", format("Its cells beyond the judged depth of investigation are drawn faint, at {0} %: the readings constrain them too weakly to draw as a body", number(100 * faintBeyond, 0))]);
        return rows;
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
        return [["decision_use", "Decision use"], ["decision_basis", "Decision basis"]].filter(([key]) => body[key]).map(([key, label]) => [label, say(String(body[key]))]);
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
            ["Share of the chargeable body", percentOf(c.chargeable_share)], ["Share inside both depths of investigation", percentOf(c.inside_both_doi_share)],
            ...(c.characteristics ? SceneBodyCharacteristics.essentials(c.characteristics) : [])];
        const characterised = c.characteristics ? SceneBodyCharacteristics.sections(c.characteristics, c) : [];
        const drawn = [["Pieces", String(c.pieces)], ["Cells", format("{0} cells of {1} m", c.cells, c.cell_m)], ...cellRows(body)];
        const side = (item, digits) => [["Body", item.id], ["Inversion", heading(item) || item.model], ["Model", item.model],
            ["Level", number(item.level, digits, item.unit)], ["Level basis", say(item.level_basis)], ["Body volume", number(item.volume_m3, 0, "m³")]];
        const decision = decisionRows(body);
        return { title: shellName(body), id: body.name, exploration: true, subtitle: "Magnetic and chargeable coincidence", rows,
            sections: [...characterised, { title: "Magnetic body", open: true, rows: side(magnetic, 4) }, { title: "Chargeable body", open: true, rows: side(chargeable, 2) },
                { title: "How it is drawn", open: true, rows: drawn }, ...(decision.length ? [{ title: "Model and fit", open: true, rows: decision }] : []),
                { title: "Location", rows: locationRows(epsg, bounds) }] };
    }
    // What a deposit-hypothesis body's band of evidence says, and how the view glows it (barren
    // ground ranked first is the band a page written before 30 November 2026 records), with the
    // bands' bounds the page carries in their slots (SceneGlossary.bands).
    const EVIDENCE_WORDS = {
        barren: "barren ground ranked first",
        weak: "a support ratio below {0}, not worth more than a bare mention: no glow",
        positive: "positive, a support ratio of {1} to {2}: faint glow",
        strong: "strong, a support ratio of {2} to {3}: bright glow",
        "very strong": "very strong, a support ratio of {3} or more: brightest glow",
    };
    /** What the band of evidence ``band`` says, in the page's language. */
    function evidenceWords(band) { const words = EVIDENCE_WORDS[band]; return words ? SceneGlossary.bands(words) : say(band); }
    // The same bands in a word each, with the glow, for a body's essentials.
    const EVIDENCE_SHORT = {
        weak: ["weak", "no glow"], positive: ["positive", "faint glow"], strong: ["strong", "bright glow"], "very strong": ["very strong", "brightest glow"],
    };
    // The band shows as a tag before its support ratio and glow (the owner's decision of 4
    // December 2026), as Blueprint's tag shows a short state.
    function evidenceRow(deposit) {
        const band = deposit.glow ?? deposit.evidence, short = band ? EVIDENCE_SHORT[band] : undefined, lead = deposit.leading;
        if (!short)
            return ["Evidence", band ? evidenceWords(band) : say("Unknown")];
        return ["Evidence", lead ? format("support ratio {0} ({1})", lead.factor_text, say(short[1])) : say(short[1]), { tag: say(short[0]) }];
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
        (``sizeEssentials``). The hover card shows the first two. A weight is said as the share
        it is, of the weight among the models its run scored, barren ground one of them: "13 %"
        alone read as a chance of a deposit (the owner's request of 14 December 2026). */
    function depositEssentials(deposit) {
        const lead = deposit.leading, first = barrenFirst(deposit), weighed = finite(deposit.barren_weight);
        const share = (weight) => deposit.models?.length ? format("{0} of the weight among the {1} models scored", percentOf(weight), deposit.models.length) : percentOf(weight);
        const barren = weighed ? (first ? format("{0}, ranked first", share(deposit.barren_weight)) : share(deposit.barren_weight)) : say(first ? "Ranked first" : "Unknown");
        const model = lead ? `${say(lead.label)}, ${share(lead.relative_weight)}` : say("None");
        return [lead && deposit.model_colour ? ["Leading deposit model", model, { swatch: deposit.model_colour }] : ["Leading deposit model", model],
            ["Barren ground", barren], evidenceRow(deposit),
            ["Rank", deposit.area ? format("{0} of {1} in {2}", deposit.rank, deposit.ranked, say(deposit.area)) : format("{0} of {1} outside the detail areas", deposit.rank, deposit.ranked)],
            ...sizeEssentials(depositDimensions(deposit)), ...(deposit.characteristics ? SceneBodyCharacteristics.essentials(deposit.characteristics) : [])];
    }
    const depositDimensions = (d) => ({ ...d, depth_to_top_m: d.depth_from_m, depth_to_base_m: d.depth_to_m });
    // The kind of inventory body a deposit-hypotheses run ranked.
    const DEPOSIT_SOURCES = { magnetic: "Magnetic body", electrical: "Chargeable body" };
    // What a deposit body's fill says (color_ramps.BODY_FILL_COLOURS), in the legend's order.
    const FILL_NAMES = { chargeability: "Chargeability", magnetic: "Magnetic susceptibility or magnetisation", resistivity: "Resistivity or conductivity" };
    // How a deposit body is drawn: solid, as every deposit body is, and in what colour. A page
    // written before the bodies were filled by their quantity (7 December 2026) records no fill,
    // and fills its bodies in their leading deposit models' colours.
    function depositDrawn(d) {
        const how = say("Solid, as every deposit body is.");
        const colour = d.fill
            ? format("Filled in its leading deposit model's colour, the dot on its label's, while Colour bodies by deposit model, under Display, is on, as it is when the page opens, and otherwise in the colour of what was measured, {0}.", say(FILL_NAMES[d.fill] ?? d.fill))
            : say("In its leading deposit model's colour.");
        const barren = barrenFirst(d) ? [say("Its run ranks barren ground above every deposit model, so barren ground is the likelier, which its label says; it glows by its support ratio all the same.")] : [];
        return [how, colour, ...barren].join(" ");
    }
    // A body a deposit-hypotheses run ranked: its essentials, then how it is drawn and why, how
    // the run ranks the deposit models for it, its size and depth in full, and the model and
    // inventory body it was drawn from.
    function depositDetails(body, epsg, bounds) {
        const d = body.deposit, lead = d.leading, band = d.glow ?? d.evidence;
        const drawn = [["Drawn", depositDrawn(d)]];
        if (band)
            drawn.push(["Evidence (Kass and Raftery, 1995)", evidenceWords(band)]);
        const ranking = { title: "Deposit models", open: true,
            rows: [["Rank", format(d.area ? "{0} of {1} in its area, by its leading deposit model's weighted support ratio against barren ground" : "{0} of {1} outside the detail areas, by its leading deposit model's weighted support ratio against barren ground", d.rank, d.ranked)],
                ["Weights", say("Each relative weight rests on the models' assumed starting weights (the licence's priors) as well as on the catalogue's drafted likelihoods; it is not a calibrated chance that a deposit exists.")]], table: {
                columns: [["rank", "Rank"], ["model", "Model"], ["factor", "Weighted support ratio against barren ground"], ["weight", "Relative weight"]],
                records: d.models.map(item => ({ rank: item.rank, model: say(item.label), factor: item.barren ? say("reference (1)") : item.factor_text, weight: item.relative_weight.toFixed(2) }))
            } };
        const source = [["Drawn from", say(DEPOSIT_SOURCES[d.method] || d.method)], ["Body", d.body], ["Model", d.model],
            ["Level", number(d.level, d.unit === "SI" ? 4 : 2, d.unit)], ["Level basis", say(d.level_basis)], ...cellRows(body), ...decisionRows(body)];
        const named = lead ? say(lead.label) : say("no deposit model ranked");
        // A body with its characteristics gives its size among them (SceneBodyCharacteristics).
        const size = d.characteristics ? SceneBodyCharacteristics.sections(d.characteristics, depositDimensions(d), depositSize(d)) : [{ title: "Size and depth", open: true, rows: depositSize(d) }];
        return { title: `${bodyName(d)} · ${named}`, id: d.body, exploration: true, subtitle: "Deposit-hypothesis body", rows: depositEssentials(d),
            sections: [{ title: "How it is drawn", open: true, rows: drawn }, ranking, ...size, { title: "Drawn from", open: true, rows: source },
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
    /** The whole of a shell, counted on the model cells it is drawn as (scene_compose: the
        volume, the shallowest top and the deepest base of its pieces), never on the surface its
        run contoured. */
    function wholeRows(body) {
        const rows = [];
        if (finite(body.volume_m3))
            rows.push(["Volume", number(body.volume_m3, 0, "m³")]);
        if (finite(body.depth_to_top_m))
            rows.push(["Top depth", number(body.depth_to_top_m, 1, "m")]);
        if (finite(body.depth_to_base_m))
            rows.push(["Base depth", number(body.depth_to_base_m, 1, "m")]);
        if (body.solid_pieces?.cells.length)
            rows.push(["Pieces drawn", String(body.solid_pieces.cells.length)]);
        return rows;
    }
    // What a shell is, said first in its details and on its card (the owner's decision of 14
    // December 2026): a reader took a shell for an anomaly body without a deposit hypothesis.
    const SHELL_IS = "Model shell: the model drawn at this level, not an anomaly body; it carries no deposit hypothesis.";
    /** A deposit-hypothesis body a piece of a shell holds, as the piece's details link to it: its
        name, its leading deposit model's short name and, where its run ranks barren ground
        first, that barren ground is the likelier. */
    function heldBody(deposit) {
        return `${bodyName(deposit)} · ${shortName(deposit)}${barrenFirst(deposit) ? ` · ${say("barren more likely")}` : ""}`;
    }
    // Each body's place on the page by its node id, made once for a scene.
    const placed = new WeakMap();
    /** The deposit-hypothesis bodies piece ``k`` of ``body`` holds, each by the key the page
        selects it by, as the pipeline found them on their cells (solid_pieces.deposits, never
        guessed here); one the page does not draw is left out. */
    function heldBodies(scene, body, k) {
        let at = placed.get(scene);
        if (!at) {
            at = new Map(scene.bodies.map((bd, i) => [bd.node_id, i]));
            placed.set(scene, at);
        }
        const index = at;
        return (body.solid_pieces?.deposits?.[k] ?? []).flatMap(id => {
            const i = index.get(id), deposit = i == null ? undefined : scene.bodies[i].deposit;
            return deposit ? [{ key: `body:${i}`, deposit }] : [];
        });
    }
    /** A shell's details, headed by what a shell is; with ``piece``, the place of one piece of its
        cells among its record's solid_pieces, picked: the deposit-hypothesis bodies it holds
        (``held``, each by the key the page selects it by, as the pipeline found them on their
        cells), then that piece's length, width, thickness and depth below ground, measured on its
        cells, then the whole shell's (wholeRows). */
    function bodyDetails(body, epsg, bounds = null, piece = null, held = []) {
        if (body.deposit)
            return depositDetails(body, epsg, bounds);
        if (body.coincidence)
            return coincidenceDetails(body, epsg, bounds);
        const pieces = piece != null && piece < (body.solid_pieces?.cells.length ?? 0) ? body.solid_pieces : null, size = pieces ? pieceDimensions(pieces, piece) : null;
        const character = pieces?.characteristics?.[piece] ?? null;
        const calibration = body.quantity_calibration, pending = body.calibration_state === 'pending';
        const unit = pending ? (calibration?.source_unit || say('unit unknown')) : (body.unit || '');
        const rows = [...(pieces ? held.map(({ key, deposit }) => ["Holds anomaly body", heldBody(deposit), { go: key }]) : []), ["Type", shellQuantity(body)], ["Threshold", number(body.level, 6, unit)]];
        if (pending)
            rows.push(["Intended physical unit", value(calibration?.unit)], ["Calibration", format("Pending: stored value × {0} + {1}; raw values retained", value(calibration?.calibration_scale), value(calibration?.calibration_offset))]);
        if (body.certainty)
            rows.push(["Drawn", say(body.certainty === "core" ? "The ground every member of the ensemble puts at or above the level" : "The ground any member of the ensemble puts at or above the level")]);
        if (body.planning_excluded)
            rows.push(["Status", say("Excluded from planning — diagnostic model")]);
        if (pieces && size) {
            if (size.cells)
                rows.push(...sizeEssentials(size), ...(character ? SceneBodyCharacteristics.essentials(character) : []), ["Measured on", format("The piece's {0} model cells of {1} m", size.cells, number(pieces.cell_m, 1))]);
            if (body.member_agreement)
                rows.push(["Certainty", format("All {0} ensemble inversions agree on {1} of the whole shell's volume", body.member_agreement.members, percentOf(body.member_agreement.all_members_share))]);
        }
        else {
            rows.push(...wholeRows(body));
            // The share of the shell every inversion of its model's sensitivity ensemble holds, at
            // once (the owner's decision of 3 December 2026).
            if (body.member_agreement)
                rows.push(["Certainty", format("All {0} ensemble inversions agree on {1} of its volume", body.member_agreement.members, percentOf(body.member_agreement.all_members_share))]);
        }
        // The title names the shell in words; the run's own name for it holds its model's identifier.
        const model = body.scope ? [["Model", body.scope]] : [];
        for (const [key, label] of [["fit_status", "Fit"], ["doi_state", "DOI state"]])
            if (body[key])
                model.push([label, say(String(body[key]))]);
        model.push(["DOI coverage", finite(body.doi_constrained_fraction) ? number(body.doi_constrained_fraction * 100, 1, "%") : say("Unknown")], ...decisionRows(body));
        if (body.exclusion_reason)
            model.push(["Exclusion reason", body.exclusion_reason]);
        const drawn = body.render_method ? [["Surface", body.render_method]] : [];
        drawn.push(...cellRows(body));
        if (body.display_cell_m)
            drawn.push(["Display cell", `${number(body.display_cell_m, 1)} m`]);
        if (body.boundary_closure)
            drawn.push(["Surface limits", body.boundary_closure]);
        if (body.drawn_within_basis)
            drawn.push(["Drawn within", say(body.drawn_within_basis)]);
        // A piece's own size in full, then the whole shell's.
        const measured = !size?.cells ? [] : character ? SceneBodyCharacteristics.sections(character, size, sizeRows(size)) : [{ title: "Size and depth", open: true, rows: sizeRows(size) }];
        const whole = pieces && size ? [...measured, { title: "Whole shell", open: true, rows: wholeRows(body) }] : [];
        const named = pieces ? ` · ${format("Piece {0} of {1}", piece + 1, pieces.cells.length)}` : "";
        return { title: (shellName(body) || say("Model body")) + named, exploration: true, subtitle: SHELL_IS, rows,
            sections: [...(body.member_agreement ? [{ title: "How certain the body is", open: true, rows: agreementRows(body.member_agreement) }] : []),
                ...whole, { title: "Model and fit", open: true, rows: model },
                ...(drawn.length ? [{ title: "How it is drawn", open: true, rows: drawn }] : []), { title: "Location", rows: locationRows(epsg, bounds) }, ...evidenceSections(body)] };
    }
    function featureDetails(overlay, feature, epsg) {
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
            rows.push([key.replaceAll("_", " "), typeof item === "object" ? JSON.stringify(item) : say(String(item))]);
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
    // A drone point cloud drawn over a dug trench (products/scene_clouds), in its trench's details:
    // its essentials among the trench's rows, the rest in a section of its own. The control
    // points are given as DPP measured them, each the cloud's median height near the point less
    // the point's own; the cloud is not moved by them.
    const centimetres = (metres) => number(Math.abs(metres) * 100, 1);
    function cloudMarkers(markers) {
        const { count, least_m: least, greatest_m: greatest, median_m: median, limit_m: limit } = markers;
        if (!count || least == null || greatest == null || median == null)
            return say("None inside the cloud");
        const lies = greatest <= 0 ? format("{0} control points: the cloud lies {1}–{2} cm below them", count, centimetres(greatest), centimetres(least))
            : least >= 0 ? format("{0} control points: the cloud lies {1}–{2} cm above them", count, centimetres(least), centimetres(greatest))
                : format("{0} control points: the cloud lies from {1} cm below to {2} cm above them", count, centimetres(least), centimetres(greatest));
        const middle = format(median <= 0 ? "median {0} cm below" : "median {0} cm above", centimetres(median));
        const within = limit == null ? "" : format(Math.max(Math.abs(least), Math.abs(greatest)) <= limit ? "within DPP's limit of {0} cm" : "beyond DPP's limit of {0} cm", centimetres(limit));
        return [lies, middle, within].filter(Boolean).join("; ");
    }
    function cloudDetails(cloud) {
        const flown = cloud.flown_utc ? `${cloud.flown_utc.replace("T", " ").replace(/:\d\d(\.\d+)?Z$/, "")} UTC` : say("Unknown");
        const ppk = cloud.ppk, base = ppk.points_timed ? (ppk.points_with_base ?? 0) / ppk.points_timed : null;
        const step = cloud.datum.add_for_egm2008_m, vertical = cloud.frame.vertical_name || (cloud.frame.vertical_epsg ? `EPSG:${cloud.frame.vertical_epsg}` : say("Unknown"));
        const left = cloud.points_withheld + cloud.points_noise;
        const rows = [
            ["Drone point cloud flown", flown],
            ["Points drawn", format("{0} of {1} recorded points, one in each {2} cm cube", cloud.points_drawn.toLocaleString("en-US"), cloud.points_recorded.toLocaleString("en-US"), number(cloud.spacing_m * 100, 1))],
            ["Cloud heights", format("{0} m added to its heights in {1} to give {2}, the view's heights", `${step >= 0 ? "+" : "−"}${number(Math.abs(step), 3)}`, vertical, cloud.datum.to)],
            ["PPK coverage", base == null ? say("Not recorded") : format("{0} % of the points timed within the base station's log, over {1} recordings", number(100 * base, 1), ppk.recordings)],
            ["Cloud against control points", cloudMarkers(cloud.markers)],
            ["Cloud source", format("DPP manifest {0}, block {1}", cloud.source.manifest, cloud.block_id)],
        ];
        const more = [
            ["Block", cloud.block_id], ["Run", cloud.run ?? say("Unknown")],
            ["Recorded frame", `EPSG:${cloud.frame.horizontal_epsg}${cloud.frame.vertical_epsg ? ` + EPSG:${cloud.frame.vertical_epsg}` : ""}`],
            ["Step to EGM2008", cloud.datum.pairs ? format("The median over {0} control points within {1} m (NMAD {2} cm)", cloud.datum.pairs, number(cloud.datum.radius_m, 0), number((cloud.datum.nmad_m ?? NaN) * 100, 2)) : say("Not recorded")],
            ["Drawn", format("The recorded point nearest the centre of each {0} cm cube, in its recorded colour: a picture of the ground, not data", number(cloud.spacing_m * 100, 1))],
            ...(left ? [["Left out", format("{0} withheld and {1} noise points", cloud.points_withheld.toLocaleString("en-US"), cloud.points_noise.toLocaleString("en-US"))]] : []),
            ...ppk.warnings.map((warning) => ["PPK log warning", format("{0} of {1} recordings: {2}", warning.recordings, ppk.recordings, warning.text)]),
            ["Producer", cloud.source.producer], ["Manifest SHA-256", cloud.source.manifest_sha256], ["Cloud SHA-256", cloud.source.cloud_sha256],
        ];
        return { rows, section: { title: "Drone point cloud", rows: more } };
    }
    function trenchDetails(trench, epsg, cloud) {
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
        const flown = cloud ? cloudDetails(cloud) : null;
        const rows = [...placed, ["Depth", trenchDimension(trench.depth)], ["Width", trenchDimension(trench.width)],
            ...placement, ["Source", trench.source], ["Layout", trench.layout], ...(flown?.rows ?? [])];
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
        return { title: trench.id, id: trench.id, subtitle: "Dug trench", rows, sections: [intervals, checks, ...(flown ? [flown.section] : []), { title: "Start", rows: start }, { title: "End", rows: end }, files] };
    }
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
    const IDENTIFIERS = new Set(["Body", "Model", "Drill run", "Field id", "Design", "Hole-value run", "Deposit-hypotheses run", "Target", "Deposit-hypothesis body", "Deposit-body hole through it", "Block", "Manifest SHA-256", "Cloud SHA-256"]);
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
        const { canvas, scene, meshes, geoMeshes, holes, overlays, state } = options;
        faintBeyond = scene.faint?.beyond_doi ?? faintBeyond;
        drawnAsBlocks = () => !!state().blocks;
        const keys = new Map();
        const add = (key, shown, details) => { keys.set(key, { key, shown, details }); };
        meshes.forEach((mesh, i) => add(`body:${i}`, () => state().visible[i], () => bodyDetails(scene.bodies[i], scene.epsg, mesh.bounds)));
        geoMeshes.forEach((mesh, i) => add(`geology:${i}`, () => state().geoVisible[i], () => ({ title: mesh.name, rows: [["Type", say("Geological surface")], ["CRS", `EPSG:${scene.epsg}`]] })));
        // A hole, and its logs, can be picked while the drill holes are shown and its area's are.
        const holeShown = (index) => state().showHoles && (index === undefined || (state().holeShown?.(index) ?? true));
        holes.forEach((hole, i) => add(`hole:${i}`, () => holeShown(i), () => {
            const details = drillDetails(hole.h, scene.epsg, options.ground);
            details.rows.push(['Display trajectory', say(hole.path_basis) || say('Not displayed — collar or trajectory coordinates incomplete')]);
            if (!hole.path)
                for (const channel of hole.h.logs || [])
                    details.sections.push({ title: `${channel.label} · source intervals, spatial position unavailable`, table: {
                            columns: [['sample_id', 'Sample'], ['from_m', 'From m'], ['to_m', 'To m'], ['value', channel.unit ? format('Source value ({0})', channel.unit) : 'Source value'], ['qualifier', 'Qualifier'], ['method', 'Method'], ['source', 'Source'], ['source_sha256', 'Source SHA256'], ['source_locator', 'Source locator'], ['notes', 'Notes']], records: channel.intervals || []
                        } });
            return details;
        }));
        for (const trench of options.trenches || [])
            add(`trench:${trench.index}`, trench.shown, () => {
                const record = scene.textured[trench.index].trench;
                return record.proposed ? proposedTrenchDetails(record.proposed) : trenchDetails(record, scene.epsg, trench.cloud);
            });
        // A piece of a shell's cells (piece:<shell>:<piece>, its place among the shell's
        // solid_pieces) is made the first time it is asked for, since a licence's shells hold
        // thousands of pieces. It is shown while its shell is.
        const pieceEntries = new Map();
        function entryOf(key) {
            const known = keys.get(key), match = /^piece:(\d+):(\d+)$/.exec(key);
            if (known || !match)
                return known;
            const i = +match[1], k = +match[2], body = scene.bodies[i];
            if (!body || !(k < (body.solid_pieces?.cells.length ?? 0)))
                return undefined;
            if (!pieceEntries.has(key))
                pieceEntries.set(key, { key, shown: () => state().visible[i], details: () => bodyDetails(body, scene.epsg, null, k, heldBodies(scene, body, k)) });
            return pieceEntries.get(key);
        }
        const staticKeys = new Map(keys);
        let overlayItems = overlays.slice(), intervalItems = [];
        // The outlines and the logs load and change apart, so each is listed again from its own
        // items whenever either changes.
        function refreshEntries() {
            keys.clear();
            for (const [key, entry] of staticKeys)
                keys.set(key, entry);
            for (const item of overlayItems)
                add(`overlay:${item.ov}:${item.ri}`, () => state().overlayVisible[item.ov], () => featureDetails(scene.overlays[item.ov], item.feature, scene.epsg));
            for (const item of intervalItems)
                add(item.key, () => holeShown(item.hole), item.details);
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
            overlayItems = items.slice();
            refreshEntries();
        }
        function setIntervals(items) {
            if (pinned?.key.startsWith('interval:') || pinned?.key.startsWith('point:') || pinned?.key.startsWith('track:'))
                clear();
            intervalItems = items.slice();
            refreshEntries();
        }
        // The nearest feature drawn under a point that has details, passing over ghosts; ``accept``
        // keeps to the features whose key it accepts (a shell, say), so a nearer hole or outline
        // does not win the pick.
        function pick(x, y, accept) {
            const key = options.pick(x, y, key => accepts(key) && (!accept || accept(key)));
            return key ? keys.get(key) ?? null : null;
        }
        // Whether a key drawn in the view is a feature with details that is no ghost.
        function accepts(key) { return keys.has(key) && !state().ghost?.(key); }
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
                    // A switch: on or off as the page holds it, ``run`` called as it is switched.
                    if (action.checked !== undefined) {
                        const label = document.createElement("label"), tick = document.createElement("input");
                        label.className = "switch";
                        tick.type = "checkbox";
                        tick.checked = action.checked;
                        tick.addEventListener("change", action.run);
                        label.append(tick, say(action.label));
                        row.append(label);
                        continue;
                    }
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
                    if (extra?.go && options.go) {
                        const key = extra.go, link = document.createElement("a");
                        link.href = "#";
                        link.textContent = text;
                        link.dataset.go = key;
                        link.addEventListener("click", event => { event.preventDefault(); options.go(key); });
                        detail.append(link);
                    }
                    else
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
            SceneGlossary.mark(panel, true);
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
            let entry = label || entryOf(options.chosen?.(event.clientX, event.clientY) ?? "") || pick(event.clientX, event.clientY);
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
            accepts, entry: entryOf,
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
    return { drillDetails, historicalDetails, bodyDetails, heldBody, heldBodies, SHELL_IS, depositEssentials, drillBasis, barrenFirst, bodyName, shortName, namedDeposits, hexColour, proposedColour, quantity, mviStage, finite, number, percentOf, featureDetails,
        proposedTrenchDetails, trenchDimension, vertexBounds, value, safeLink, shellName, levelGroup, depositLabel, depositLabelTerms, depositSource, evidenceWords, FILL_NAMES, TIER_TAGS, TIER_KEYS, TRENCH_CLASSES, PROPOSED_CLASSES, proposedClass, marked, install };
})();
