// scene_body_characteristics.js is generated from scene_body_characteristics.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* A body's characteristics in its details (the owner's request of 8 December 2026): a deposit
   body's, and each piece's of a shell's drawn solid, as the pipeline read them from the body's
   own cells where the view was made (body_characteristics.of_cells,
   scene_characteristics.read_properties). The page computes none of them: it says what the record
   holds and, where the body's shape does not support a value, why it is absent. In the order the
   owner's reference gives them: where the body lies and how, how big it is, what the models read
   in it, how far it can be trusted and what kind of body it is. Its numbers and words are read
   through SceneInspection's, which shows every other body's. */
const SceneBodyCharacteristics = (() => {
    const say = SceneI18n.t, format = SceneI18n.format;
    const number = (value: unknown, digits = 0, unit = "") => SceneInspection.number(value, digits, unit);
    const percent = (share: number | null | undefined) => SceneInspection.percentOf(share);
    const finite = (value: unknown): value is number => SceneInspection.finite(value);
    const bearing = (value: number) => `${String(Math.round(value) % 360).padStart(3, "0")}°`;
    /** The depth and volume a body's own record gives (a deposit body's or a piece's), which its
        characteristics do not repeat. */
    type Size = {depth_to_top_m?: number | null | undefined; depth_to_base_m?: number | null | undefined; volume_m3?: number | null | undefined};
    // The shapes body_characteristics.shape_of names, and on what basis.
    const SHAPES: Record<string, string> = {tabular: "Tabular", "pipe-like": "Pipe-like", lenticular: "Lenticular", irregular: "Irregular"};
    const SHAPE_BASIS: Record<string, string> = {
        tabular: "Its intermediate span is at least three times its shortest: a sheet (a judgement, as the body inventory classes its bodies).",
        "pipe-like": "Its longest span is at least three times its intermediate: a pipe (a judgement, as the body inventory classes its bodies).",
        lenticular: "Its shortest span is at most two thirds of its intermediate but more than a third: flattened (Zingg, 1935), not a sheet.",
        irregular: "No span is three times the next, and it is not flattened (Zingg, 1935).",
    };
    // Why a body has no plane, by the record's plane. The strike, the dip and its direction, the
    // extents along them and the true thickness all go with the plane, so one row says why.
    const NO_PLANE: Record<string, string> = {
        "open at depth": "None: open at depth and dipping under 45°, its plane would be the depth of investigation's",
        "too few cells": "None: too few cells to have a shape",
    };
    // What a body is (body_characteristics): a piece of a model shell is no anomaly body (the
    // owner's decision of 14 December 2026); a page written before then calls it a geophysical
    // anomaly body, as it calls a coincidence volume.
    const KINDS: Record<string, [name: string, meaning: string]> = {
        "model shell piece": ["Model shell piece", "Model cells at or above the shell's level, joined face to face: the model drawn at that level where the survey measured a contrast, not an anomaly body and not rock seen; it carries no deposit hypothesis."],
        "geophysical anomaly body": ["Geophysical anomaly body", "The model cells at or above a shell's level: where the survey measured a contrast, not rock seen."],
        "interpreted geological body": ["Interpreted geological body", "A model's body that a deposit-hypotheses run scored against the deposit models: an interpretation of the survey, not rock seen."],
    };
    // The depths of investigation the body inventory judges a model by (body_inventory._DOI_LABEL),
    // and a coincidence volume's, inside both its models'; a piece's is the model field and level
    // its solid was cut at, as recorded.
    const DOI_BASES: Record<string, string> = {reference_pair: "the reference-pair depth of investigation", sensitivity: "the sensitivity depth of investigation",
        both: "both models' depths of investigation"};
    const basis = (name: string) => say(DOI_BASES[name] ?? name);
    const given = (c: SceneCharacteristics) => c.plane === "defined" || c.plane === "weakly defined";
    // How well its plane is defined, by how flattened it is, or why it has none.
    function plane(c: SceneCharacteristics): string {
        const ratio = number(c.shortest_to_middle, 2);
        if (c.plane === "defined") return format("Defined: shortest axis {0} of the middle", ratio);
        if (c.plane === "weakly defined") return format("Weakly defined: shortest axis {0} of the middle", ratio);
        if (c.plane === "not flattened") return format("None: not flattened, its shortest axis {0} of the middle, so it has no plane", ratio);
        return say(NO_PLANE[c.plane] ?? "None");
    }
    function plunge(c: SceneCharacteristics): string {
        if (!finite(c.plunge_deg)) return say(c.shape ? "None: no span is 1.5 times the next, so it has no long axis" : NO_PLANE["too few cells"]!);
        if (!finite(c.trend_deg)) return format("{0}°, vertical: no trend", number(c.plunge_deg));
        return format("{0}° towards {1}", number(c.plunge_deg), bearing(c.trend_deg));
    }
    // Counted face to face, as the inventory separates its bodies; a drawn piece whose surface
    // joins its cells across edges and corners is one piece on the page and several here.
    function pieces(c: SceneCharacteristics): string { return c.pieces === 1 ? say("One connected piece") : format("{0} groups of cells touching face to face", c.pieces); }
    /** The rows a body's essentials add, of the six a reference asks for before drilling
        (strike, dip, dip direction, true thickness, depth to top and continuity), after the
        depth its essentials already give. */
    function essentials(c: SceneCharacteristics): DetailRow[] {
        const continuity = finite(c.inside_doi_share) ? format("{0}; {1} inside the depth of investigation", pieces(c), percent(c.inside_doi_share)) : pieces(c);
        return [["Orientation", given(c) ? orientation(c) : plane(c)], ...(given(c) ? [["True thickness", number(c.true_thickness_m, 0, "m")] as DetailRow] : []),
            ["Continuity", continuity]];
    }
    /** One line for a body's hover card: its depth to top, its strike and dip or that it has no
        clear orientation, and its true thickness where it has a plane. */
    function hoverLine(c: SceneCharacteristics | null | undefined, size: Size): string | null {
        if (!c) return null;
        const top = format("Top {0}", number(size.depth_to_top_m, 0, "m"));
        if (!given(c)) return `${top} · ${say("No clear orientation")}`;
        return `${top} · ${orientation(c)} · ${format("{0} thick", number(c.true_thickness_m, 0, "m"))}`;
    }
    // A level plane has no strike and no dip direction, and a vertical one dips to neither side
    // (target_geometry.attitude_of): the record holds none for them, never a bearing.
    const level = (c: SceneCharacteristics) => !finite(c.strike_deg);
    const upright = (c: SceneCharacteristics) => !level(c) && !finite(c.dip_direction_deg);
    // Its strike and dip, marked where its plane is only weakly defined; none where it has none.
    function orientation(c: SceneCharacteristics): string {
        if (!given(c)) return say("No clear orientation");
        const found = level(c) ? say("Horizontal: no strike or dip direction")
            : upright(c) ? format("Strike {0}, vertical", bearing(c.strike_deg!))
            : format("Strike {0}, dip {1}° towards {2}", bearing(c.strike_deg!), number(c.dip_deg), bearing(c.dip_direction_deg!));
        return c.plane === "weakly defined" ? `${found}, ${say("weakly defined")}` : found;
    }
    function geometry(c: SceneCharacteristics, size: Size): DetailRow[] {
        const [x, y, z] = c.centroid_m;
        const rows: DetailRow[] = [["Centroid coordinates (X, Y, Z)", `${number(x, 1)}, ${number(y, 1)}, ${number(z, 1)} m`],
            ["Depth to top", number(size.depth_to_top_m, 1, "m")], ["Depth to bottom", number(size.depth_to_base_m, 1, "m")], ["Orientation", plane(c)]];
        if (given(c)) rows.push(["Strike azimuth", level(c) ? say("None: horizontal") : bearing(c.strike_deg!)],
            ["Dip angle", `${number(c.dip_deg)}°, ${say(c.dip_class ?? "")}`],
            ["Dip direction", level(c) ? say("None: horizontal") : upright(c) ? say("Either side: vertical") : bearing(c.dip_direction_deg!)]);
        return [...rows, ["Plunge and trend", plunge(c)]];
    }
    function size(c: SceneCharacteristics, own: Size, more: DetailRow[]): DetailRow[] {
        const [a, b, s] = c.axes_m;
        const shape = c.shape ? (c.equant ? format("{0}, equant", say(SHAPES[c.shape] ?? c.shape)) : say(SHAPES[c.shape] ?? c.shape)) : say(NO_PLANE["too few cells"]!);
        const along = (value: number | null) => level(c) ? say("None: horizontal") : number(value, 0, "m");
        const rows: DetailRow[] = given(c) ? [["Strike length", along(c.strike_length_m)], ["Down-dip extent", along(c.down_dip_extent_m)],
            ["True thickness", number(c.true_thickness_m, 0, "m")]] : [];
        rows.push(["Volume", number(own.volume_m3, 0, "m³")], ["Morphology", shape]);
        if (c.shape) rows.push(["Morphology basis", say(SHAPE_BASIS[c.shape] ?? "")]);
        rows.push(["Principal spans", format("{0} × {1} × {2} m, longest first", number(a), number(b), number(s))]);
        // The size rows the body's details gave before it had characteristics, but those given
        // above, and the reading the last group gives in full.
        const shown = new Set(["Top depth", "Base depth", "Volume", "Reading"]);
        return [...rows, ...more.filter(([label]) => !shown.has(label))];
    }
    const quantityValue = (v: number, unit: string) => `${v.toLocaleString("en-US", {maximumSignificantDigits: 4})}${unit ? " " + unit : ""}`;
    function properties(c: SceneCharacteristics): DetailSection {
        const found = c.properties ?? [];
        if (!found.length) return {title: "Physical properties", open: true, rows: [["Physical properties", say("No model of the view interprets its cells")]]};
        return {title: "Physical properties", open: true,
            rows: [["Reading", say("Each model's own values in the body's cells, where the model interprets them: the median, and the 10th to 90th percentiles.")]],
            table: {columns: [["property", "Property"], ["median", "Median"], ["range", "P10–P90"], ["read", "Cells read"], ["model", "Model"], ["run", "Run"]],
                records: found.map(p => ({property: SceneInspection.quantity(p.quantity), median: quantityValue(p.median, p.unit),
                    range: `${quantityValue(p.p10, "")}–${quantityValue(p.p90, p.unit)}`, read: `${p.cells} (${percent(p.share)})`, model: p.model, run: p.run}))}};
    }
    // How the body moves where its run drew it at other levels: a piece, the pieces of the other
    // levels of its shell it shares cells with; a deposit body, its inventory's variants.
    function levels(c: SceneCharacteristics): DetailSection["table"] | null {
        const columns: [string, string][] = [["level", "Level"], ["pieces", "Pieces"], ["top", "Depth to top"], ["base", "Depth to bottom"], ["volume", "Volume"]];
        if (c.levels?.length) return {columns, records: c.levels.map(l => ({level: number(l.level, 4), pieces: l.pieces ? String(l.pieces) : say("None"),
            top: l.pieces ? number(l.depth_to_top_m, 1, "m") : "–", base: l.pieces ? number(l.depth_to_base_m, 1, "m") : "–", volume: l.pieces ? number(l.volume_m3, 0, "m³") : "–"}))};
        if (!c.variants?.length) return null;
        // The inventory names a variant by its family and what sets it: "cutoff p80", "doi sensitivity".
        const variant = (v: {family: string; name: string}) => {
            const rest = v.name.replace(/^(cutoff|doi) /, "");
            return v.family === "cutoff" ? format("Cutoff {0}", rest) : v.family === "doi" ? format("Cut at {0}", basis(rest)) : v.name;
        };
        return {columns: [["variant", "Variant"], ["level", "Level"], ["kept", "Cells kept"], ["top", "Depth to top"], ["base", "Depth to bottom"], ["volume", "Volume"]],
            records: c.variants.map(v => ({variant: variant(v), level: number(v.level, 4),
                kept: v.present ? percent(v.kept_share) : say("Not drawn"), top: number(v.depth_to_top_m, 1, "m"), base: number(v.depth_to_base_m, 1, "m"), volume: number(v.volume_m3, 0, "m³")}))};
    }
    function continuity(c: SceneCharacteristics): DetailSection {
        const rows: DetailRow[] = [["Pieces", pieces(c)]];
        if (finite(c.inside_doi_share)) rows.push(["Inside the depth of investigation", c.doi_basis ? format("{0} of its cells, by {1}", percent(c.inside_doi_share), basis(c.doi_basis)) : percent(c.inside_doi_share)]);
        const others = Object.entries(c.other_doi_shares ?? {});
        if (others.length) rows.push(["Inside the other depths of investigation", others.map(([name, share]) => format("{0} by {1}", percent(share), basis(name))).join(", ")]);
        if (finite(c.open_base_share)) rows.push(["Open at depth", format("{0} of its columns end where the model stops interpreting the ground", percent(c.open_base_share))]);
        if (finite(c.ensemble_share)) rows.push(["Ensemble", format("Every member of its model's ensemble holds {0} of its cells", percent(c.ensemble_share))]);
        if (c.members) rows.push(["Ensemble", c.members.present ? format("{0} of {1} members draw it, keeping a median {2} of its cells", c.members.present, c.members.count, percent(c.members.kept_share)) : format("None of {0} members draws it", c.members.count)]);
        if (c.plane_spread_deg) rows.push(["Plane spread", format("{0}° median, {1}° at P90, over the variants that keep a plane", number(c.plane_spread_deg[0]), number(c.plane_spread_deg[1]))]);
        // A span from the highest cutoff to the lowest only where both sides of its level were
        // tested and it is found at each (target_geometry.threshold_extent_record).
        if (finite(c.threshold_volume_ratio)) rows.push(["Volume across the cutoffs", format(c.threshold_extent_status === "unresolved"
            ? "{0} times from the highest cutoff to the lowest: at the lower it merges with the ground around it"
            : c.threshold_extent_status === "one_sided" ? "{0} times across the cutoffs on one side of its level only: its edge on the other side was not tested"
            : "{0} times from the highest cutoff to the lowest, under the tenfold that would merge it with the ground around it", number(c.threshold_volume_ratio, 1))]);
        else if (c.threshold_extent_status === "disappears") rows.push(["Volume across the cutoffs", say("None: it is absent at a tested cutoff, so its size is known only where it is found")]);
        else if (c.threshold_extent_status === "not_tested") rows.push(["Volume across the cutoffs", say("Not tested: every cutoff coincides with its own level")]);
        rows.push(["Cell size", format("{0} m cells: no length is known more finely than a cell", number(c.cell_m, 1))]);
        const table = levels(c);
        return table ? {title: "Continuity and uncertainty", open: true, rows, table} : {title: "Continuity and uncertainty", open: true, rows};
    }
    function kind(c: SceneCharacteristics): DetailSection {
        const [name, meaning] = KINDS[c.kind] ?? [c.kind, ""];
        return {title: "What this body is", open: true, rows: [["Class", say(name)], ...(meaning ? [["Reading", say(meaning)] as DetailRow] : []),
            ["Not a mineralized body", say("A mineralized body is one that drilled, assayed intervals define; a mineral resource body is never assigned here.")],
            ["Not given", say("Tonnage, grade, density, contained metal, recovery, stripping ratio and resource class: they are never taken from geophysics, and under the JORC Code these bodies are exploration information, not a mineral resource.")]]};
    }
    /** A body's characteristics as its details' groups: geometry and orientation, size (with
        ``more``, the size rows its details give besides), physical properties, continuity and
        uncertainty, and what the body is. ``own`` is the depth and volume of its own record. */
    function sections(c: SceneCharacteristics, own: Size, more: DetailRow[] = []): DetailSection[] {
        return [{title: "Geometry and orientation", open: true, rows: geometry(c, own)}, {title: "Size", open: true, rows: size(c, own, more)},
            properties(c), continuity(c), kind(c)];
    }
    return {essentials, hoverLine, sections};
})();
