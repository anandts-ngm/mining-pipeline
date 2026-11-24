// scene_minimap.js is generated from scene_minimap.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The overview map: a small plan of the licence in a corner of the page, north up and at one scale
   east and north, with its outlines (the licence, the areas, the IP lines) and the camera: where
   it stands, the ground it sees and the point it looks at. A click moves that point there. It is
   presentation only: it draws the outlines the view already holds and changes no value. */
const SceneMinimap = (() => {
    const say = (text) => typeof SceneI18n !== "undefined" ? SceneI18n.t(text) : text;
    const letter = (code) => typeof SceneI18n !== "undefined" ? SceneI18n.letter(code) : code;
    // The largest the map is drawn, in CSS pixels, and the margin kept inside it.
    const WIDTH = 200, MAX_HEIGHT = 160, MIN_HEIGHT = 80, MARGIN = 6;
    // The light ground a dotted line's dots are drawn on, the colour of its legend swatch's chip.
    const DOTTED_GROUND = "#d8d2c4";
    /** ``extent`` is the plan's west, south, east and north in world metres; ``onPick`` takes the
        easting and northing of a click, and ``onFold`` is told when the map folds or unfolds. */
    function create(host, extent, onPick, onFold) {
        const [west, south, east, north] = extent;
        const scale = Math.min((WIDTH - 2 * MARGIN) / Math.max(east - west, 1), (MAX_HEIGHT - 2 * MARGIN) / Math.max(north - south, 1));
        const width = WIDTH, height = Math.max(MIN_HEIGHT, Math.round((north - south) * scale + 2 * MARGIN));
        // The plan is centred in the canvas, so a short licence keeps its true shape.
        const left = (width - (east - west) * scale) / 2, top = (height - (north - south) * scale) / 2;
        const toCanvas = (e, n) => [left + (e - west) * scale, top + (north - n) * scale];
        const header = document.createElement("div"), title = document.createElement("span"), fold = document.createElement("button");
        header.className = "minimap-header";
        fold.type = "button";
        header.append(title, fold);
        const canvas = document.createElement("canvas"), ratio = Math.max(1, window.devicePixelRatio || 1);
        canvas.width = Math.round(width * ratio);
        canvas.height = Math.round(height * ratio);
        canvas.style.width = `${width}px`;
        canvas.style.height = `${height}px`;
        // The map opens folded, as every panel of the page does (the owner's request of 23 November
        // 2026); its button unfolds it.
        let folded = true, last = { lines: [], camera: null };
        canvas.hidden = folded;
        host.replaceChildren(header, canvas);
        function relabel() {
            title.textContent = say("Overview map");
            // The button shows a chevron the page's style draws, turned down while the map is unfolded.
            fold.title = say(folded ? "Show the overview map" : "Hide the overview map");
            fold.setAttribute("aria-expanded", String(!folded));
            canvas.title = say("Click a place to look at it");
        }
        fold.addEventListener("click", () => { folded = !folded; canvas.hidden = folded; relabel(); if (!folded)
            draw(last.lines, last.camera); onFold(); });
        canvas.addEventListener("click", event => {
            const box = canvas.getBoundingClientRect(), x = event.clientX - box.left, y = event.clientY - box.top;
            onPick(west + (x - left) / scale, north - (y - top) / scale);
        });
        function draw(lines, camera) {
            last = { lines, camera };
            if (folded)
                return;
            const context = canvas.getContext("2d");
            if (!context)
                return;
            context.setTransform(ratio, 0, 0, ratio, 0, 0);
            context.clearRect(0, 0, width, height);
            context.lineJoin = "round";
            context.lineCap = "round";
            // A dotted line is drawn in its dots over a band of light ground, as its legend swatch
            // shows it: the map's own dark ground would hide black dots.
            for (const line of lines) {
                if (line.points.length < 2)
                    continue;
                context.beginPath();
                line.points.forEach(([e, n], k) => { const [x, y] = toCanvas(e, n); if (k)
                    context.lineTo(x, y);
                else
                    context.moveTo(x, y); });
                if (line.dotted) {
                    context.strokeStyle = DOTTED_GROUND;
                    context.lineWidth = line.width + 1.6;
                    context.stroke();
                    context.setLineDash([line.width, line.width]);
                    context.lineCap = "butt";
                }
                context.strokeStyle = line.colour;
                context.lineWidth = line.width;
                context.stroke();
                context.setLineDash([]);
                context.lineCap = "round";
            }
            if (camera) {
                if (camera.footprint.length > 2) {
                    context.beginPath();
                    camera.footprint.forEach(([e, n], k) => { const [x, y] = toCanvas(e, n); if (k)
                        context.lineTo(x, y);
                    else
                        context.moveTo(x, y); });
                    context.closePath();
                    context.fillStyle = "rgba(141,216,255,.18)";
                    context.fill();
                    context.strokeStyle = "rgba(141,216,255,.8)";
                    context.lineWidth = 1;
                    context.stroke();
                }
                const [ex, ey] = toCanvas(camera.eye[0], camera.eye[1]), [tx, ty] = toCanvas(camera.target[0], camera.target[1]);
                context.beginPath();
                context.setLineDash([3, 3]);
                context.moveTo(ex, ey);
                context.lineTo(tx, ty);
                context.strokeStyle = "#8dd8ff";
                context.lineWidth = 1;
                context.stroke();
                context.setLineDash([]);
                context.beginPath();
                context.moveTo(tx - 4, ty);
                context.lineTo(tx + 4, ty);
                context.moveTo(tx, ty - 4);
                context.lineTo(tx, ty + 4);
                context.strokeStyle = "#ffe08a";
                context.lineWidth = 1.5;
                context.stroke();
                context.beginPath();
                context.arc(ex, ey, 3, 0, 2 * Math.PI);
                context.fillStyle = "#8dd8ff";
                context.fill();
            }
            context.fillStyle = "#e6e6e6";
            context.font = `10px ${getComputedStyle(document.body).fontFamily}`;
            context.textAlign = "right";
            context.textBaseline = "top";
            context.fillText(`${letter("N")} ↑`, width - 3, 2);
        }
        relabel();
        return {
            draw,
            // The page's language changed: the words again, and the map as it was.
            relabel: () => { relabel(); draw(last.lines, last.camera); },
            toCanvas,
            get folded() { return folded; },
        };
    }
    return { create };
})();
