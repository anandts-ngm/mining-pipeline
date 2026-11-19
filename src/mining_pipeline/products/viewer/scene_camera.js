// scene_camera.js is generated from scene_camera.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* Camera coordinates are relative to the scene origin, in displayed metres. */
const SceneCamera = (() => {
    const FOV = 0.7;
    // The least a step of the wheel moves the camera in, as a share of the scene's span per 100 pixels.
    const MIN_STEP = 2e-4;
    function create(span) {
        if (!Number.isFinite(span) || span <= 0)
            throw Error('Camera span must be positive');
        let yaw, pitch, target, distance;
        function reset() {
            yaw = 0.6;
            pitch = 0.9;
            target = [0, 0, 0];
            distance = span * 1.6;
        }
        function rotate(dx, dy) {
            if (!Number.isFinite(dx) || !Number.isFinite(dy))
                return;
            yaw += dx * 0.01;
            pitch = Math.max(-1.5707, Math.min(1.5707, pitch + dy * 0.01));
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
        function pan(dx, dy) {
            if (!Number.isFinite(dx) || !Number.isFinite(dy))
                return;
            const m = view(), x = dx * distance * 0.0015, y = -dy * distance * 0.0015;
            // Panning moves the world-space orbit pivot, so close-up rotation keeps
            // the inspected location centred instead of swinging about the licence origin.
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
            const m = view(), half = Math.tan(FOV / 2) * distance, x = ndcX * aspect * half, y = ndcY * half;
            return target.map((value, i) => value + m[i * 4] * x + m[i * 4 + 1] * y);
        }
        // A preset turns the camera about the point it looks at: yaw 0 looks north, pi/2 east;
        // pitch 0 looks straight down, pi/2 level.
        function orient(nextYaw, nextPitch) {
            if (!Number.isFinite(nextYaw) || !Number.isFinite(nextPitch))
                return;
            yaw = nextYaw;
            pitch = Math.max(-1.5707, Math.min(1.5707, nextPitch));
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
        reset();
        return { view, rotate, pan, zoom, pointAt, reset, orient, frame, lookAt, get distance() { return distance; },
            get yaw() { return yaw; }, get pitch() { return pitch; }, get target() { return target.slice(); }, fov: FOV };
    }
    // The near and far planes for a camera ``distance`` from its pivot with its eye at ``eye``,
    // over a scene whose drawn box has ``corners`` (scene-relative, displayed metres). The far
    // plane lies just past the farthest corner, so nothing drawn is cut off however far out the
    // camera goes. A depth buffer resolves its range in proportion to the near plane, so the
    // near plane is kept within a ten thousandth of the far one: a near plane a thousandth of
    // a close camera's distance under a far plane fixed at forty spans resolved depth to metres a
    // kilometre away, and distant shells, ground and grid lines fought over their pixels as the
    // camera turned. It is never more than half the camera's distance, so what the camera looks
    // at is never cut away.
    function depthRange(eye, corners, distance) {
        let farthest = 0;
        for (const corner of corners) {
            const reach = Math.hypot(corner[0] - eye[0], corner[1] - eye[1], corner[2] - eye[2]);
            if (Number.isFinite(reach))
                farthest = Math.max(farthest, reach);
        }
        const far = Math.max(farthest * 1.05, distance * 2, 1);
        const near = Math.min(distance * 0.5, Math.max(distance * 1e-3, far * 1e-4));
        return { near, far };
    }
    // ``anchorAt(clientX, clientY)`` gives the drawn point under a pixel in displayed metres, or
    // null over empty space, where the wheel zooms about the pivot plane under the cursor.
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
            drag = { id: event.pointerId, x: event.clientX, y: event.clientY, startX: event.clientX, startY: event.clientY, button: event.button, moved: false };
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
            const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
            drag.x = event.clientX;
            drag.y = event.clientY;
            drag.moved = true;
            if (drag.button === 1 || drag.button === 2 || event.shiftKey)
                camera.pan(dx, dy);
            else
                camera.rotate(dx, dy);
            draw();
        });
        window.addEventListener('pointerup', stop);
        window.addEventListener('pointercancel', stop);
        canvas.addEventListener('lostpointercapture', stop);
        window.addEventListener('blur', () => stop());
    }
    return { create, install, depthRange };
})();
