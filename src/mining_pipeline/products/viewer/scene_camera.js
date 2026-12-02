// scene_camera.js is generated from scene_camera.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* Camera coordinates are relative to the scene origin, in displayed metres. */
const SceneCamera = (() => {
    const FOV = 0.7;
    // The least a step of the wheel moves the camera in, as a share of the scene's span per 100 pixels.
    const MIN_STEP = 2e-4;
    // The camera's tilt runs from straight down (0) to level (MAX_PITCH), as a map viewer's does.
    // Past straight down the camera would look back the way it came with the world's up pointing
    // down the screen, the far ground at its foot: a drag up past the plan view would turn the
    // scene over.
    const MAX_PITCH = 1.5707;
    // How far above the ground a turn keeps the eye, at least: GROUND_CLEARANCE of its distance
    // from the point it turns about, and never less than MIN_CLEARANCE displayed metres.
    const GROUND_CLEARANCE = 0.01, MIN_CLEARANCE = 1;
    const isPoint = (value) => Array.isArray(value) && value.length === 3 && value.every(Number.isFinite);
    /** ``ground(x, y)`` is the height of the ground drawn at a point (scene-relative, displayed
        metres), or null where none is drawn; turning keeps the camera above it. */
    function create(span, ground = null) {
        if (!Number.isFinite(span) || span <= 0)
            throw Error('Camera span must be positive');
        let yaw, pitch, target, distance;
        // Where on the screen the point the camera turns about is drawn, in normalised device
        // coordinates from the middle (a lens shifted across the image, as a view camera's is):
        // the view frames a licence in the part of the screen no panel covers while it still
        // turns about the licence's own middle.
        let shift;
        // Where reset returns the camera to: the oblique view of the whole span until the page
        // keeps the view it opens on (``keepHome``).
        let home = { yaw: 0.6, pitch: 0.9, target: [0, 0, 0], distance: span * 1.6, shift: [0, 0] };
        function reset() {
            yaw = home.yaw;
            pitch = home.pitch;
            target = home.target.slice();
            distance = home.distance;
            shift = [home.shift[0], home.shift[1]];
        }
        function keepHome() {
            home = { yaw, pitch, target: target.slice(), distance, shift: [shift[0], shift[1]] };
        }
        const tilt = (value) => Math.max(0, Math.min(MAX_PITCH, value));
        function eyeAt() {
            const m = view();
            return target.map((value, i) => value + m[i * 4 + 2] * distance);
        }
        // Puts the pivot on the line of sight at the depth of ``point``, the camera and its view
        // unchanged, so the camera then turns, pans and zooms about where the reader is looking
        // rather than about a pivot left wherever the opening view or the last zoom put it (the
        // opening pivot lies in the middle of the box under the licence, hundreds of metres below
        // the ground, and the wheel draws it only part of the way to what it closes in on).
        function rebase(point) {
            const m = view(), eye = eyeAt(), depth = -point.reduce((sum, value, i) => sum + (value - eye[i]) * m[i * 4 + 2], 0);
            if (!(depth > 1e-9 * span))
                return;
            target = eye.map((value, i) => value - m[i * 4 + 2] * depth);
            distance = depth;
        }
        function clearOfGround(eye) {
            const height = ground ? ground(eye[0], eye[1]) : null;
            return height === null || !Number.isFinite(height) || eye[2] >= height + Math.max(MIN_CLEARANCE, GROUND_CLEARANCE * distance);
        }
        // A drag turns the camera about ``about``, the point drawn under the cursor where the drag
        // began, which therefore stays on its pixel as the view turns around it (as in a 3-D map
        // viewer); without one, about the pivot. A turn never takes the camera from above the
        // ground into it: it tilts no lower than the ground allows, and one the ground leaves no
        // room for is not made. A camera already below the ground (the wheel carries on through
        // it) turns freely.
        function rotate(dx, dy, about = null) {
            if (!Number.isFinite(dx) || !Number.isFinite(dy))
                return;
            if (isPoint(about))
                rebase(about);
            const m = view(), eye = eyeAt(), start = { yaw, pitch, target: target.slice() }, clear = clearOfGround(eye);
            // Where ``about`` lies in the view: across, up and along the line of sight.
            const local = isPoint(about) ? [0, 1, 2].map(row => [0, 1, 2].reduce((sum, k) => sum + m[k * 4 + row] * (about[k] - eye[k]), 0)) : null;
            const turn = (nextPitch) => {
                yaw = start.yaw + dx * 0.01;
                pitch = nextPitch;
                target = start.target.slice();
                if (!local)
                    return;
                const r = view(), seen = [0, 1, 2].map(k => r[k * 4] * local[0] + r[k * 4 + 1] * local[1] + r[k * 4 + 2] * local[2]);
                target = about.map((value, k) => value - seen[k] - r[k * 4 + 2] * distance);
            };
            const wanted = tilt(pitch + dy * 0.01);
            turn(wanted);
            if (!clear || clearOfGround(eyeAt()))
                return;
            turn(0);
            if (!clearOfGround(eyeAt())) {
                yaw = start.yaw;
                pitch = start.pitch;
                target = start.target;
                return;
            }
            let low = 0, high = wanted;
            for (let k = 0; k < 24; k++) {
                const middle = (low + high) / 2;
                turn(middle);
                if (clearOfGround(eyeAt()))
                    low = middle;
                else
                    high = middle;
            }
            turn(low);
        }
        function view() {
            const c = Math.cos(yaw), s = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch);
            return [
                c, cp * s, -sp * s, 0, -s, cp * c, -sp * c, 0, 0, sp, cp, 0,
                -(c * target[0] - s * target[1]) || 0,
                -(cp * s * target[0] + cp * c * target[1] + sp * target[2]) || 0,
                sp * s * target[0] + sp * c * target[1] - cp * target[2] - distance, 1
            ];
        }
        // Panning moves the camera and its pivot square to the line of sight, so that ``grab``, the
        // point drawn under the cursor where the drag began, follows the cursor across a viewport
        // ``height`` pixels high (without one, the plane through the pivot does): the reader drags
        // the ground itself, however near or far it is.
        function pan(dx, dy, height, grab = null) {
            if (!Number.isFinite(dx) || !Number.isFinite(dy) || !(height > 0))
                return;
            if (isPoint(grab))
                rebase(grab);
            const m = view(), metres = distance * 2 * Math.tan(FOV / 2) / height, x = dx * metres, y = -dy * metres;
            target = target.map((value, i) => value - m[i * 4] * x - m[i * 4 + 1] * y);
        }
        // ``anchor`` is the point under the cursor. Scaling the camera and its pivot about it
        // keeps that point on the same pixel, so the wheel closes in on what it points at and
        // the pivot follows, instead of every zoom converging on wherever the pivot happens to be.
        // Scaling closes a share of the gap each step, so near a surface the steps would shrink
        // toward nothing and the wheel would stall in front of it, the translucent ground above a
        // section among them. Where a step in would move the camera less than ``MIN_STEP`` of the
        // span per 100 pixels of wheel, it flies on by that much instead, along the ray to the
        // anchor while the anchor is ahead (so it keeps its pixel) and straight ahead once it is
        // passed, keeping its distance to the pivot: the wheel carries on through the surface.
        function zoom(delta, mode = 0, height = 1, anchor = null) {
            const pixels = delta * (mode === 1 ? 16 : mode === 2 ? height : 1);
            if (!Number.isFinite(pixels))
                return;
            const next = Math.max(span * 1e-5, Math.min(span * 1e4, distance * Math.exp(Math.max(-20, Math.min(20, pixels * 0.001)))));
            const m = view(), back = [m[2], m[6], m[10]], eye = target.map((value, i) => value + back[i] * distance);
            const given = Array.isArray(anchor) && anchor.length === 3 && anchor.every(Number.isFinite);
            const toAnchor = given ? anchor.map((value, i) => value - eye[i]) : null;
            const ahead = toAnchor !== null && toAnchor.reduce((sum, value, i) => sum - value * back[i], 0) > 0;
            if (pixels < 0) {
                const step = span * MIN_STEP * Math.min(5, -pixels / 100);
                const gap = ahead ? Math.hypot(...toAnchor) : distance;
                if (gap * (1 - next / distance) < step) {
                    const direction = ahead ? toAnchor.map(value => value / gap) : back.map(value => -value);
                    target = target.map((value, i) => value + direction[i] * step);
                    return;
                }
            }
            // A point the camera has flown past is behind it: the zoom then keeps the pivot.
            if (ahead) {
                const scale = next / distance;
                target = target.map((value, i) => anchor[i] + (value - anchor[i]) * scale);
            }
            distance = next;
        }
        // The point on the plane through the pivot, square to the view, under normalised device
        // coordinates (-1..1, y up) of a viewport ``aspect`` wide per unit of height.
        function pointAt(ndcX, ndcY, aspect) {
            if (![ndcX, ndcY, aspect].every(Number.isFinite) || aspect <= 0)
                return null;
            const m = view(), half = Math.tan(FOV / 2) * distance, x = (ndcX - shift[0]) * aspect * half, y = (ndcY - shift[1]) * half;
            return target.map((value, i) => value + m[i * 4] * x + m[i * 4 + 1] * y);
        }
        // A preset turns the camera about the point it looks at: yaw 0 looks north, pi/2 east;
        // pitch 0 looks straight down, pi/2 level.
        function orient(nextYaw, nextPitch) {
            if (!Number.isFinite(nextYaw) || !Number.isFinite(nextPitch))
                return;
            yaw = nextYaw;
            pitch = tilt(nextPitch);
        }
        // Look at a point (scene-relative, displayed metres) from far enough to see ``extent``.
        function frame(point, extent) {
            if (!point.every(Number.isFinite) || !Number.isFinite(extent) || extent <= 0)
                return;
            target = point.slice();
            distance = extent * 1.6;
        }
        // Look at a point from where the camera is turned and how far off it is now.
        function lookAt(point) {
            if (point.length !== 3 || !point.every(Number.isFinite))
                return;
            target = point.slice();
        }
        // Puts the camera where a link to the view records it: the point it turns about
        // (scene-relative, displayed metres), its yaw and tilt, its distance from that point and
        // its lens shift, each kept within the limits a reader's own moves keep.
        function place(pose) {
            if (!isPoint(pose.target) || ![pose.yaw, pose.pitch, pose.distance, ...pose.shift].every(Number.isFinite) || !(pose.distance > 0))
                return;
            yaw = pose.yaw;
            pitch = tilt(pose.pitch);
            target = pose.target.slice();
            distance = Math.max(span * 1e-5, Math.min(span * 1e4, pose.distance));
            shift = [pose.shift[0], pose.shift[1]];
        }
        // Frame sets of points (scene-relative, displayed metres) without turning: each set's
        // width and height on the screen at most its ``fill`` of the screen rectangle ``rect``
        // (normalised device coordinates west, south, east and north, y up) of a viewport
        // ``aspect`` wide per unit of height, the tightest at it, and the sets together in the
        // middle of the rectangle. The camera turns about the middle of their box; perspective
        // makes a point's place on the screen depend on how far off it is, so the distance is
        // corrected until the framing holds, and the lens is then shifted to put them in the
        // rectangle's middle.
        function fit(sets, aspect, rect) {
            const used = sets.filter(set => set.points.length && set.fill > 0 && set.points.every(p => p.length === 3 && p.every(Number.isFinite)));
            if (!used.length || !(aspect > 0) || !rect.every(Number.isFinite) || !(rect[2] > rect[0]) || !(rect[3] > rect[1]))
                return;
            const all = used.flatMap(set => set.points), lo = [0, 1, 2].map(i => Math.min(...all.map(p => p[i]))), hi = [0, 1, 2].map(i => Math.max(...all.map(p => p[i])));
            target = lo.map((value, i) => (value + hi[i]) / 2);
            distance = Math.max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2], 1) * 1.6;
            const lens = 1 / Math.tan(FOV / 2);
            // Each set's extent on the screen with the lens unshifted, and theirs together.
            const extents = () => {
                const m = view(), out = [];
                for (const set of used) {
                    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
                    for (const p of set.points) {
                        const vx = m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12], vy = m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13], vz = m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14];
                        if (vz > -1e-6 * distance)
                            return null;
                        const nx = lens / aspect * vx / -vz, ny = lens * vy / -vz;
                        x0 = Math.min(x0, nx);
                        x1 = Math.max(x1, nx);
                        y0 = Math.min(y0, ny);
                        y1 = Math.max(y1, ny);
                    }
                    out.push([x0, y0, x1, y1]);
                }
                return out;
            };
            for (let step = 0; step < 60; step++) {
                const boxes = extents();
                if (!boxes) {
                    distance *= 2;
                    continue;
                }
                const scale = Math.max(...boxes.map(([x0, y0, x1, y1], k) => Math.max((x1 - x0) / ((rect[2] - rect[0]) * used[k].fill), (y1 - y0) / ((rect[3] - rect[1]) * used[k].fill))));
                if (!(scale > 0))
                    break;
                distance *= scale;
                if (Math.abs(scale - 1) < 1e-5)
                    break;
            }
            const boxes = extents();
            if (!boxes) {
                shift = [0, 0];
                return;
            }
            const x0 = Math.min(...boxes.map(b => b[0])), y0 = Math.min(...boxes.map(b => b[1])), x1 = Math.max(...boxes.map(b => b[2])), y1 = Math.max(...boxes.map(b => b[3]));
            shift = [(rect[0] + rect[2] - x0 - x1) / 2, (rect[1] + rect[3] - y0 - y1) / 2];
        }
        reset();
        return { view, rotate, pan, zoom, pointAt, reset, keepHome, orient, frame, lookAt, fit, place, get distance() { return distance; }, get shift() { return [shift[0], shift[1]]; },
            get yaw() { return yaw; }, get pitch() { return pitch; }, get target() { return target.slice(); }, fov: FOV };
    }
    // The near and far planes for a camera ``distance`` from its pivot with its eye at ``eye``,
    // over a scene whose drawn box has ``corners`` (scene-relative, displayed metres). The far
    // plane lies just past the farthest corner, so nothing drawn is cut off however far out the
    // camera goes. A depth buffer resolves its range in proportion to the near plane, so the
    // near plane is kept within a ten thousandth of the far one: a near plane a thousandth of
    // a close camera's distance under a far plane fixed at forty spans resolved depth to metres a
    // kilometre away, and distant shells, ground and grid lines fought over their pixels as the
    // camera turned. Where the eye is outside the box nothing drawn is nearer than the box, so
    // the near plane goes out to half the eye's distance from it: a licence-wide view stands
    // kilometres off, and a near plane at a thousandth of its pivot's distance resolved depth there
    // to most of a metre, under which shells a few decimetres apart fought over their pixels. It
    // is never more than half the camera's distance, so what the camera looks at is never cut away.
    function depthRange(eye, corners, distance) {
        let farthest = 0;
        const low = [Infinity, Infinity, Infinity], high = [-Infinity, -Infinity, -Infinity];
        for (const corner of corners) {
            const reach = Math.hypot(corner[0] - eye[0], corner[1] - eye[1], corner[2] - eye[2]);
            if (!Number.isFinite(reach))
                continue;
            farthest = Math.max(farthest, reach);
            for (let k = 0; k < 3; k++) {
                low[k] = Math.min(low[k], corner[k]);
                high[k] = Math.max(high[k], corner[k]);
            }
        }
        const outside = farthest > 0 ? Math.hypot(...[0, 1, 2].map(k => Math.max(low[k] - eye[k], 0, eye[k] - high[k]))) : 0;
        const far = Math.max(farthest * 1.05, distance * 2, 1);
        const near = Math.min(distance * 0.5, Math.max(distance * 1e-3, far * 1e-4, outside * 0.5));
        return { near, far };
    }
    // ``anchorAt(clientX, clientY)`` gives the drawn point under a pixel in displayed metres, or
    // null over empty space, where the wheel zooms about the pivot plane under the cursor. A drag
    // finds the point under the cursor once, where it began: a turn goes round it and a pan carries
    // it with the cursor; over empty space a turn goes round the pivot.
    function install(camera, canvas, labels, draw, anchorAt = null) {
        let drag = null, wheel = null;
        function anchorUnder(x, y) {
            const drawn = anchorAt ? anchorAt(x, y) : null;
            if (Array.isArray(drawn) && drawn.every(Number.isFinite))
                return drawn;
            const rect = typeof canvas.getBoundingClientRect === 'function' ? canvas.getBoundingClientRect() : null;
            if (!rect || !(rect.width > 0) || !(rect.height > 0))
                return null;
            return camera.pointAt((x - rect.left) / rect.width * 2 - 1, 1 - (y - rect.top) / rect.height * 2, rect.width / rect.height);
        }
        // One turn of the wheel is many events. Zooming about a point keeps it under the
        // cursor, so the point found by the gesture's first event serves the rest of it.
        function zoomAt(event) {
            const fresh = !wheel || event.timeStamp - wheel.time > 300
                || Math.hypot(event.clientX - wheel.x, event.clientY - wheel.y) > 4;
            if (fresh)
                wheel = { x: event.clientX, y: event.clientY, anchor: anchorUnder(event.clientX, event.clientY) };
            wheel.time = event.timeStamp;
            camera.zoom(event.deltaY, event.deltaMode, canvas.clientHeight, wheel.anchor);
        }
        function stop(event) {
            if (event?.pointerId !== undefined && drag && event.pointerId !== drag.id)
                return;
            const id = drag?.id;
            drag = null;
            if (id !== undefined && canvas.hasPointerCapture(id))
                canvas.releasePointerCapture(id);
        }
        function start(event) {
            if (event.button > 2 || drag)
                return;
            drag = { id: event.pointerId, x: event.clientX, y: event.clientY, startX: event.clientX, startY: event.clientY, button: event.button, moved: false, anchor: null };
            if (event.isTrusted && event.target === canvas)
                canvas.setPointerCapture(event.pointerId);
            event.preventDefault();
        }
        for (const element of [canvas, labels]) {
            element.style.touchAction = 'none';
            element.addEventListener('pointerdown', start);
            element.addEventListener('contextmenu', event => event.preventDefault());
            element.addEventListener('wheel', event => {
                event.preventDefault();
                zoomAt(event);
                draw();
            }, { passive: false });
        }
        window.addEventListener('pointermove', event => {
            if (!drag || event.pointerId !== drag.id)
                return;
            if (!drag.moved && Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY) <= 4)
                return;
            if (!drag.moved && anchorAt) {
                const drawn = anchorAt(drag.startX, drag.startY);
                drag.anchor = isPoint(drawn) ? drawn : null;
            }
            const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
            drag.x = event.clientX;
            drag.y = event.clientY;
            drag.moved = true;
            if (drag.button === 1 || drag.button === 2 || event.shiftKey)
                camera.pan(dx, dy, canvas.clientHeight, drag.anchor);
            else
                camera.rotate(dx, dy, drag.anchor);
            draw();
        });
        window.addEventListener('pointerup', stop);
        window.addEventListener('pointercancel', stop);
        canvas.addEventListener('lostpointercapture', stop);
        window.addEventListener('blur', () => stop());
    }
    return { create, install, depthRange };
})();
