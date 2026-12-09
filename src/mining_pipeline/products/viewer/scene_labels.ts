// scene_labels.js is generated from scene_labels.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* Which of the labels the view could write it writes, so that no two overlap. Every label is a
   candidate with its place on the screen, its size and its kind; the kinds take turns by rank
   (``RANKS``), and a label is written only where it keeps GAP pixels clear of every label written
   before it and overlaps no panel over the view. A label that may stand beside the point it names
   (``beside``) tries a few places around it; one that finds no room is left out, and comes back
   when the camera gives it some, unless it is to be written always (``always``), as a deposit
   body's name is: it then moves farther out, as far as REACH, to the nearest clear place in the
   rows above and below its point, with a line back to it (``leader``), and only where none is
   clear takes its own place over the labels there, though never under a panel, where it could
   not be read. */
const SceneLabels = (() => {
    // The order the kinds of label take their places in: an area's name before a deposit body's,
    // a body's before a line's, a line's before any other feature's, and the coordinate ticks
    // last, since the grid lines they name still show where they are. A measurement is the
    // reader's own and is always written. A dropper's depth comes straight after the proposed
    // holes: the droppers are drawn only while the reader asks for them, and written after the
    // lines, features and tracks a licence-wide view holds, their depths found no room.
    const RANKS: Record<string, number> = {measure: 0, area: 1, deposit: 2, best: 3, proposed: 4, depth: 4.5, line: 5, hole: 6, feature: 7, track: 8, station: 9.5, tick: 10};
    // The space kept clear around each label, in pixels, so two never touch.
    const GAP = 3;
    type Box = {x0: number; y0: number; x1: number; y1: number};
    /** A label the view could write: its text and kind, the point it names on the screen (its
        middle there, shifted by ``dy`` of its height), its size, its rank and, among labels of
        one rank, its ``order`` (the lower the sooner). Where the label would overlap one
        written before it, it may stand beside the point instead (``beside``); a label written
        ``always`` that finds no clear place is written at its own place all the same, unless a
        panel covers it there. A written label drawn away from its point is marked ``leader``. */
    type Candidate = {text: string; kind: string; x: number; y: number; width: number; height: number; rank: number; order: number; dy?: number; opacity?: number; beside?: boolean; always?: boolean; shift?: [number, number]; leader?: boolean};
    // Where a label that may stand beside its point tries in turn when its own place is taken:
    // above, below, right and left of it, then at its four corners, each just clear of the
    // point, as a share of the label's height down and a side (1 right, -1 left).
    const BESIDE: [number, number][] = [[0, 0], [0, -1.4], [0, 1.4], [1, 0], [-1, 0], [1, -1.4], [-1, -1.4], [1, 1.4], [-1, 1.4]];
    // Where a label written always tries next, once every place of BESIDE is taken: the same
    // directions twice and three times as far out, so a crowded body's name moves a little
    // away from it before it is written over another.
    const FARTHER: [number, number][] = [2, 3].flatMap(k => BESIDE.slice(1).map(([x, y]): [number, number] => [x * k, y * k]));
    // How far from its point a label standing to its right or left begins, in pixels.
    const SIDE = 6;
    // How far from its point, in pixels, a label written always may move to find a clear place,
    // a line then leading back to the point: on Nudengiin Khar's opening view the sixty-one
    // bodies' names cluster over six areas at 1600 by 900, and this lets each find a clear row.
    const REACH = 640;
    function box(item: Candidate, gap: number, shift: [number, number] = [0, 0]): Box {
        const x = item.x + shift[0] * (item.width / 2 + SIDE), top = item.y - item.height * (0.5 - (item.dy ?? 0) - shift[1]);
        return {x0: x - item.width / 2 - gap, y0: top - gap, x1: x + item.width / 2 + gap, y1: top + item.height + gap};
    }
    function overlap(a: Box, b: Box) { return a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1; }
    /** The point of ``own`` nearest the point ``x``, ``y``, and how far it lies. */
    function nearest(own: Box, x: number, y: number): [number, number, number] {
        const px = Math.max(own.x0, Math.min(x, own.x1)), py = Math.max(own.y0, Math.min(y, own.y1));
        return [px, py, Math.hypot(px - x, py - y)];
    }
    /** The places a label written always tries once BESIDE and FARTHER are taken, nearest its
        point first: the rows above and below it one label and GAP apart, each at seventeen
        places across, an eighth of the label apart, from wholly left of the point to wholly
        right, out to REACH. They depend on the label's size alone, so each size's are worked out
        once. */
    const leaderPlacesBySize = new Map<string, [number, number][]>();
    function leaderPlaces(item: Candidate): [number, number][] {
        const key = `${item.width}x${item.height}x${item.dy ?? 0}`, known = leaderPlacesBySize.get(key);
        if (known) return known;
        const rows = Math.ceil(REACH / (item.height + GAP)), step = (item.height + GAP) / item.height, places: [number, number, number][] = [];
        for (let k = -rows; k <= rows; k++) for (let j = -8; j <= 8; j++) {
            const shift: [number, number] = [j / 4, k * step], far = nearest(box(item, 0, shift), item.x, item.y)[2];
            if (far <= REACH) places.push([shift[0], shift[1], far]);
        }
        const sorted = places.sort((a, b) => a[2] - b[2]).map(([x, y]): [number, number] => [x, y]);
        leaderPlacesBySize.set(key, sorted);
        return sorted;
    }
    /** The candidates to write, in the order they took their places: by rank, then order, each
        written where it lies wholly on the ``width`` by ``height`` screen and clear of every
        label written before it and of ``obstacles`` (the panels over the view, as boxes). A label
        written beside its point records where (``shift``, in the units of ``BESIDE``), and
        ``at`` gives the middle of the place it took. A label written ``always`` that may stand
        beside its point tries FARTHER too, then the rows out to REACH (``leaderPlaces``);
        finding no clear place it takes its own place, or else the first of its places beside it
        that lies wholly on the screen and under no panel, over the labels there. A place under
        a panel is never taken, since a label there cannot be read through it, so one whose
        every place on the screen is under a panel is left out. A label written always that
        lies more than its height from its point is marked ``leader``. */
    function place<T extends Candidate>(candidates: T[], width: number, height: number, obstacles: Box[] = []): T[] {
        const order = candidates.map((item, index) => ({item, index}))
            .sort((a, b) => a.item.rank - b.item.rank || a.item.order - b.item.order || a.index - b.index);
        const out: T[] = [];
        // The places written so far, kept by the cells of a coarse grid they cover, so a place is
        // checked against the labels near it alone: a crowded view tries a thousand places for
        // each of tens of labels at every frame. A place off the screen, which no label written
        // on it can meet, is kept by the cells along the screen's edge alone.
        const CELL = 64, columns = Math.ceil(width / CELL), rows = Math.ceil(height / CELL), taken = new Map<number, Box[]>();
        const cells = (own: Box, visit: (cell: number) => boolean | void) => {
            const clamp = (value: number, most: number) => Math.max(-1, Math.min(most, Math.floor(value / CELL)));
            for (let cx = clamp(own.x0, columns); cx <= clamp(own.x1, columns); cx++)
                for (let cy = clamp(own.y0, rows); cy <= clamp(own.y1, rows); cy++) if (visit((cx + 1) * (rows + 2) + cy + 1)) return true;
            return false;
        };
        const take = (own: Box) => { cells(own, cell => { const list = taken.get(cell); if (list) list.push(own); else taken.set(cell, [own]); }); };
        const crowded = (spaced: Box) => cells(spaced, cell => !!taken.get(cell)?.some(other => overlap(spaced, other)));
        const onScreen = (own: Box) => own.x0 >= 0 && own.y0 >= 0 && own.x1 <= width && own.y1 <= height;
        const write = (item: T, shift: [number, number]) => {
            const own = box(item, 0, shift), leader = !!item.always && nearest(own, item.x, item.y)[2] > item.height;
            take(own);
            out.push(shift[0] || shift[1] ? {...item, shift, ...(leader ? {leader} : {})} : item);
        };
        for (const {item} of order) {
            if (!(item.width >= 0 && item.height >= 0) || ![item.x, item.y].every(Number.isFinite)) continue;
            if (item.rank === RANKS.measure) { take(box(item, 0)); out.push(item); continue; }
            const shifts = item.beside ? (item.always ? [...BESIDE, ...FARTHER] : BESIDE) : BESIDE.slice(0, 1);
            const clear = (shift: [number, number]) => {
                const own = box(item, 0, shift);
                return onScreen(own) && !obstacles.some(other => overlap(own, other)) && !crowded(box(item, GAP, shift));
            };
            const found = shifts.find(clear) ?? (item.always && item.beside ? leaderPlaces(item).find(clear) : undefined);
            if (found) { write(item, found); continue; }
            if (!item.always) continue;
            const shift = shifts.find(one => {
                const own = box(item, 0, one);
                return onScreen(own) && !obstacles.some(other => overlap(own, other));
            });
            if (shift) write(item, shift);
        }
        return out;
    }
    /** The line from a label marked ``leader`` back to its point, from the point to the nearest
        point of the label's place, or null for a label written at or beside its point. */
    function leader(item: Candidate): [number, number, number, number] | null {
        if (!item.leader) return null;
        const [x, y] = nearest(box(item, 0, item.shift), item.x, item.y);
        return [item.x, item.y, x, y];
    }
    /** The middle of the place a written label took on the screen. */
    function at(item: Candidate): [number, number] {
        const shift = item.shift ?? [0, 0];
        return [item.x + shift[0] * (item.width / 2 + SIDE), item.y + shift[1] * item.height];
    }
    /** The step through one axis's ticks that keeps their labels apart: the least of 1, 2 and 5
        times a power of ten for which every tick whose ``index`` it divides is clear of the next
        such tick. The ticks stay on round values, the step growing as the axis shrinks on the
        screen. */
    function thin<T extends Candidate>(ticks: T[], index: (tick: T) => number): number {
        for (let power = 1; power < 1e6; power *= 10) for (const factor of [1, 2, 5]) {
            const step = factor * power, kept = ticks.filter(tick => index(tick) % step === 0);
            const boxes = kept.map(tick => box(tick, 0)), spaced = kept.map(tick => box(tick, GAP));
            if (spaced.every((one, i) => boxes.every((other, j) => j <= i || !overlap(one, other)))) return step;
        }
        return Infinity;
    }
    /** How opaque the name of an outline or line is: none until what it names is drawn ``least``
        times the label's own width across, whole from ``full`` times, so a line's name comes in
        as the camera nears it and is never written over a line too short to carry it. */
    function bySize(span: number, width: number, least = 1.5, full = 2.5) {
        if (!(span > 0) || !(width > 0)) return 0;
        return Math.max(0, Math.min(1, (span / width - least) / (full - least)));
    }
    return {RANKS, GAP, BESIDE, FARTHER, REACH, place, at, leader, thin, bySize};
})();
