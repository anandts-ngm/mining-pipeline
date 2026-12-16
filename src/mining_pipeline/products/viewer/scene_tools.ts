// scene_tools.js is generated from scene_tools.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The slice, the measured line and the map furniture's arithmetic, and the one way the page waits
   for the browser's next frame (``nextFrame``). Positions here are scene-relative (world minus the
   scene origin), in true metres; the GPU draws elevations multiplied by the vertical
   exaggeration. */
const SceneTools = (() => {
    // A point this far beyond the slice, in metres, is still kept: a section drawn on the
    // slice's own plane lies on its edge, where rounding may put a point a hair beyond it.
    const KEPT_TOLERANCE_M = 1e-3;
    // Whether the slice keeps a point: mode 1 keeps a slab, mode 2 cuts away everything
    // above an elevation, so a sliced-away part is neither drawn, picked nor measured.
    function kept(clip: Clip | null | undefined, x: number, y: number, z: number) {
        if (!clip || !clip.mode) return true;
        if (clip.mode === 1) return Math.abs((x - clip.c[0]) * clip.n[0] + (y - clip.c[1]) * clip.n[1] + (z - (clip.cz ?? 0)) * (clip.nz ?? 0)) <= clip.w / 2 + KEPT_TOLERANCE_M;
        return z <= clip.z + KEPT_TOLERANCE_M;
    }
    // A section striking ``azimuth`` (degrees from grid north) through ``centre`` (scene-relative;
    // its elevation is read only where the section dips), dipping ``dip`` degrees: at 90 it is
    // vertical, below 90 it dips toward the azimuth plus 90 and above 90 toward the azimuth less
    // 90, at 180 less the dip. ``offset`` moves it along its normal.
    function slab(azimuth: number, centre: number[], offset: number, width: number, dip = 90): ClipSlab {
        const a = azimuth * Math.PI / 180, d = dip * Math.PI / 180, across = dip === 90 ? 1 : Math.sin(d);
        const n: Vec2 = [Math.cos(a) * across, -Math.sin(a) * across], c: Vec2 = [centre[0] + n[0] * offset, centre[1] + n[1] * offset];
        if (dip === 90) return {mode: 1, n, c, w: width};
        const nz = Math.cos(d);
        return {mode: 1, n, c, w: width, nz, cz: (centre[2] ?? 0) + nz * offset};
    }
    // Where a section dips toward and how steeply, as a geologist states it: the dip (0 to 90)
    // and its direction (degrees from grid north).
    function dipOf(azimuth: number, dip: number) {
        return dip <= 90 ? {dip, toward: (azimuth + 90) % 360} : {dip: 180 - dip, toward: (azimuth + 270) % 360};
    }
    // From A to B: slope and horizontal distance, rise, grid azimuth and plunge (down positive).
    function measure(a: ArrayLike<number>, b: ArrayLike<number>) {
        const dx = b[0] - a[0], dy = b[1] - a[1], dz = b[2] - a[2], horizontal = Math.hypot(dx, dy);
        return {slope: Math.hypot(horizontal, dz), horizontal, vertical: dz,
            azimuth: horizontal ? (Math.atan2(dx, dy) * 180 / Math.PI + 360) % 360 : null,
            plunge: Math.atan2(-dz, horizontal) * 180 / Math.PI};
    }
    // The dashes of the straight line from ``a`` to ``b`` (points of one dimension, two or
    // three), each ``on`` long with a gap ``off`` long after it, from ``a``: each its two ends.
    function dashes(a: ArrayLike<number>, b: ArrayLike<number>, on: number, off: number) {
        const length = Math.hypot(...Array.from(a, (value, k) => b[k] - value)), out: number[][][] = [];
        const at = (d: number) => Array.from(a, (value, k) => value + (b[k] - value) * d / length);
        for (let from = 0; from < length; from += on + off) out.push([at(from), at(Math.min(length, from + on))]);
        return out;
    }
    // A round length (1, 2 or 5 times a power of ten) near ``metres``.
    function niceLength(metres: number) {
        if (!(metres > 0)) return 0;
        const power = Math.pow(10, Math.floor(Math.log10(metres))), n = metres / power;
        return (n >= 5 ? 5 : n >= 2 ? 2 : 1) * power;
    }
    function crsName(scene: {frame?: {horizontal_crs?: string} | null; epsg?: number | null}) {
        const match = /^(?:PROJCRS|PROJCS)\["([^"]+)"/.exec(scene.frame?.horizontal_crs || '');
        return match ? `${match[1]} (EPSG:${scene.epsg})` : `EPSG:${scene.epsg}`;
    }
    // ``run`` once at the browser's next frame however often it is asked for before then
    // (``request``), or after ``wait`` milliseconds where no frame comes first: a browser draws
    // no frames for a page it hides, nor headless Chrome under virtual time for a while. ``cancel``
    // forgets a request; ``pending`` says whether one waits.
    function nextFrame(run: () => void, wait = 50) {
        let frame = 0, late: ReturnType<typeof setTimeout> | undefined, queued = false;
        const cancel = () => { if (!queued) return; queued = false; cancelAnimationFrame(frame); clearTimeout(late); };
        const fire = () => { cancel(); run(); };
        return {
            request: () => { if (queued) return; queued = true; frame = requestAnimationFrame(fire); late = setTimeout(fire, wait); },
            cancel, pending: () => queued,
        };
    }
    return {kept, slab, dipOf, measure, dashes, niceLength, crsName, nextFrame};
})();
