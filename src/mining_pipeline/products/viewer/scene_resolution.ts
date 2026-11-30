// scene_resolution.js is generated from scene_resolution.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The share of its full resolution the view is drawn at. The full resolution is one pixel of the
   canvas for each pixel of the page. While the camera moves, a frame the graphics card cannot draw
   in time makes the motion lag, and the number of pixels drawn is most of a frame's cost on an
   integrated card, so where the reader has asked for it (``enabled``, off unless they switch it
   on) the view is drawn at MINIMUM of its resolution across and up, once two frames in a row
   arrive later than BUDGET_MS after the one before. It stays there until the camera stops: the
   reader lets go of the view, or no motion comes for REST_MS (a turn of the wheel has no end of
   its own). It is then drawn again at full resolution at once. A frame at rest is always drawn in
   full, and with the setting off every frame is, so the view at rest is the same picture either
   way. */
const SceneResolution = (() => {
    // The least share of the full resolution across and up: 0.75 draws 56 % of the pixels.
    const MINIMUM = 0.75;
    // A frame's budget, the interval of a 60 Hz screen. The page draws in step with the screen,
    // so a frame that misses its budget arrives a whole interval late; LATE allows for the
    // jitter of the events that carry the motion.
    const BUDGET_MS = 1000 / 60, LATE = 1.5;
    // How long without motion before the camera counts as stopped, where nothing else says so.
    const REST_MS = 120;
    type Timer = ReturnType<typeof setTimeout>;
    function create(redraw: () => void, now: () => number = () => performance.now(),
        later: (task: () => void, ms: number) => Timer = (task, ms) => setTimeout(task, ms), cancel: (timer: Timer) => void = timer => clearTimeout(timer)) {
        let enabled = false, scale = 1, last: number | null = null, late = 0, timer: Timer | null = null;
        // The camera has stopped: the next frame is drawn at full resolution, now if the last
        // one was not.
        function rest() {
            if (timer !== null) cancel(timer);
            timer = null; last = null; late = 0;
            if (scale !== 1) { scale = 1; redraw(); }
        }
        // The camera has moved and the view is about to be drawn again.
        function moved() {
            if (!enabled) return;
            const time = now();
            if (last !== null) {
                late = time - last > BUDGET_MS * LATE ? late + 1 : 0;
                if (late >= 2) scale = MINIMUM;
            }
            last = time;
            if (timer !== null) cancel(timer);
            timer = later(rest, REST_MS);
        }
        return {
            moved, rest,
            get scale() { return scale; },
            get enabled() { return enabled; },
            set enabled(value: boolean) { enabled = value; if (!value) rest(); },
        };
    }
    return {create, MINIMUM, BUDGET_MS, LATE, REST_MS};
})();
