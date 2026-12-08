// scene_tools.js is generated from scene_tools.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The slice, the measured line and the map furniture's arithmetic. Positions here are
   scene-relative (world minus the scene origin), in true metres; the GPU draws elevations
   multiplied by the vertical exaggeration. */
const SceneTools = (() => {
    // Whether the slice keeps a point: mode 1 keeps a vertical slab, mode 2 cuts away everything
    // above an elevation, so a sliced-away part is neither drawn, picked nor measured.
    function kept(clip: Clip | null | undefined, x: number, y: number, z: number) {
        if (!clip || !clip.mode) return true;
        if (clip.mode === 1) return Math.abs((x - clip.c[0]) * clip.n[0] + (y - clip.c[1]) * clip.n[1]) <= clip.w / 2;
        return z <= clip.z;
    }
    // A section striking ``azimuth`` (degrees from grid north) through ``centre``: its normal.
    function slab(azimuth: number, centre: number[], offset: number, width: number): ClipSlab {
        const a = azimuth * Math.PI / 180, n: Vec2 = [Math.cos(a), -Math.sin(a)];
        return {mode: 1, n, c: [centre[0] + n[0] * offset, centre[1] + n[1] * offset], w: width};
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
    return {kept, slab, measure, dashes, niceLength, crsName};
})();
