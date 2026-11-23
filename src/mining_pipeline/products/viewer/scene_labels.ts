// scene_labels.js is generated from scene_labels.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* Which of the labels the view could write it writes, so that no two overlap. Every label is a
   candidate with its place on the screen, its size and its kind; the kinds take turns by rank
   (``RANKS``), and a label is written only where it keeps GAP pixels clear of every label written
   before it and overlaps no panel over the view. A label that may stand beside the point it names
   (``beside``) tries a few places around it; one that finds no room is left out, and comes back
   when the camera gives it some. */
const SceneLabels = (() => {
    // The order the kinds of label take their places in: an area's name before a deposit body's,
    // a body's before a line's, a line's before any other feature's, and the coordinate ticks
    // last, since the grid lines they name still show where they are. A measurement is the
    // reader's own and is always written.
    const RANKS: Record<string, number> = {measure: 0, area: 1, deposit: 2, best: 3, proposed: 4, line: 5, hole: 6, feature: 7, track: 8, part: 9, tick: 10};
    // The space kept clear around each label, in pixels, so two never touch.
    const GAP = 3;
    type Box = {x0: number; y0: number; x1: number; y1: number};
    /** A label the view could write: its text and kind, the point it names on the screen (its
        middle there, shifted by ``dy`` of its height), its size, its rank and, among labels of
        one rank, its ``order`` (the lower the sooner). Where the label would overlap one
        written before it, it may stand beside the point instead (``beside``). */
    type Candidate = {text: string; kind: string; x: number; y: number; width: number; height: number; rank: number; order: number; dy?: number; opacity?: number; beside?: boolean; shift?: [number, number]};
    // Where a label that may stand beside its point tries in turn when its own place is taken:
    // above, below, right and left of it, then at its four corners, each just clear of the
    // point, as a share of the label's height down and a side (1 right, -1 left).
    const BESIDE: [number, number][] = [[0, 0], [0, -1.4], [0, 1.4], [1, 0], [-1, 0], [1, -1.4], [-1, -1.4], [1, 1.4], [-1, 1.4]];
    // How far from its point a label standing to its right or left begins, in pixels.
    const SIDE = 6;
    function box(item: Candidate, gap: number, shift: [number, number] = [0, 0]): Box {
        const x = item.x + shift[0] * (item.width / 2 + SIDE), top = item.y - item.height * (0.5 - (item.dy ?? 0) - shift[1]);
        return {x0: x - item.width / 2 - gap, y0: top - gap, x1: x + item.width / 2 + gap, y1: top + item.height + gap};
    }
    function overlap(a: Box, b: Box) { return a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1; }
    /** The candidates to write, in the order they took their places: by rank, then order, each
        written where it lies wholly on the ``width`` by ``height`` screen and clear of every
        label written before it and of ``obstacles`` (the panels over the view, as boxes). A label
        written beside its point records where (``shift``, one of ``BESIDE``), and ``at`` gives
        the middle of the place it took. */
    function place<T extends Candidate>(candidates: T[], width: number, height: number, obstacles: Box[] = []): T[] {
        const order = candidates.map((item, index) => ({item, index}))
            .sort((a, b) => a.item.rank - b.item.rank || a.item.order - b.item.order || a.index - b.index);
        const taken: Box[] = [], out: T[] = [];
        for (const {item} of order) {
            if (!(item.width >= 0 && item.height >= 0) || ![item.x, item.y].every(Number.isFinite)) continue;
            if (item.rank === RANKS.measure) { taken.push(box(item, 0)); out.push(item); continue; }
            for (const shift of item.beside ? BESIDE : BESIDE.slice(0, 1)) {
                const own = box(item, 0, shift), spaced = box(item, GAP, shift);
                if (own.x0 < 0 || own.y0 < 0 || own.x1 > width || own.y1 > height) continue;
                if (obstacles.some(other => overlap(own, other)) || taken.some(other => overlap(spaced, other))) continue;
                taken.push(own); out.push(shift[0] || shift[1] ? {...item, shift} : item);
                break;
            }
        }
        return out;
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
    return {RANKS, GAP, BESIDE, place, at, thin, bySize};
})();
