// scene_minimap.js is generated from scene_minimap.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The overview map: a small plan of the licence in a panel of the page, north up and at one scale
   east and north, with its outlines (the licence, the areas, the IP lines) and the camera: where
   it stands, the ground it sees and the point it looks at. A click moves that point there. It is
   presentation only: it draws the outlines the view already holds and changes no value. */
const SceneMinimap = (() => {
    const say = SceneI18n.t;
    const letter = (code) => typeof SceneI18n !== "undefined" ? SceneI18n.letter(code) : code;
    // The largest the map is drawn, in CSS pixels, and the margin kept inside it.
    const WIDTH = 200, MAX_HEIGHT = 160, MIN_HEIGHT = 80, MARGIN = 6;
    // The light ground a dark line is drawn on, the colour of a dashed legend swatch's chip.
    const LIGHT_GROUND = "#d8d2c4";
    // A line as dark as this or darker (its relative luminance, 0 to 255) is drawn on the light
    // ground: the licence boundary and the areas' outlines are black.
    const DARK = 80;
    const darkLine = (css) => {
        const rgb = /rgb\((\d+),(\d+),(\d+)\)/.exec(css.replace(/\s/g, ""));
        return !!rgb && 0.2126 * +rgb[1] + 0.7152 * +rgb[2] + 0.0722 * +rgb[3] <= DARK;
    };
    // A dashed line's dash and gap, in line widths.
    const DASH = [4, 2.5];
    // The page's colours the map draws its camera and its words in, the custom properties of the
    // page's style named here (Blueprint's blue 5 for the camera, its gold 5 for the point it looks
    // at, the text's light gray 5), with the same colours where the style gives none.
    const COLOURS = { camera: ["--map-camera", "#8abbff"], target: ["--map-target", "#fbd065"], text: ["--text", "#f6f7f9"] };
    /** ``extent`` is the plan's west, south, east and north in world metres; ``onPick`` takes the
        easting and northing of a click. The map is drawn only while its panel is shown. */
    function create(host, extent, onPick) {
        const [west, south, east, north] = extent;
        const scale = Math.min((WIDTH - 2 * MARGIN) / Math.max(east - west, 1), (MAX_HEIGHT - 2 * MARGIN) / Math.max(north - south, 1));
        const width = WIDTH, height = Math.max(MIN_HEIGHT, Math.round((north - south) * scale + 2 * MARGIN));
        // The plan is centred in the canvas, so a short licence keeps its true shape.
        const left = (width - (east - west) * scale) / 2, top = (height - (north - south) * scale) / 2;
        const toCanvas = (e, n) => [left + (e - west) * scale, top + (north - n) * scale];
        const canvas = document.createElement("canvas"), ratio = Math.max(1, window.devicePixelRatio || 1), hint = document.createElement("div");
        canvas.width = Math.round(width * ratio);
        canvas.height = Math.round(height * ratio);
        canvas.style.width = `${width}px`;
        canvas.style.height = `${height}px`;
        hint.className = "note";
        host.replaceChildren(canvas, hint);
        const style = getComputedStyle(document.documentElement);
        const colour = (key) => style.getPropertyValue(COLOURS[key][0]).trim() || COLOURS[key][1];
        // The camera's footprint is its colour at 18 % inside and 80 % along its edge.
        const faded = (css, alpha) => { const hex = /^#([0-9a-f]{6})$/i.exec(css); if (!hex)
            return css; const value = parseInt(hex[1], 16); return `rgba(${value >> 16},${(value >> 8) & 255},${value & 255},${alpha})`; };
        let last = { lines: [], camera: null };
        const shown = () => host.isConnected && !host.closest("[hidden]");
        function relabel() {
            hint.textContent = say("Click a place to look at it");
            canvas.title = say("Click a place to look at it");
        }
        canvas.addEventListener("click", event => {
            const box = canvas.getBoundingClientRect(), x = event.clientX - box.left, y = event.clientY - box.top;
            onPick(west + (x - left) / scale, north - (y - top) / scale);
        });
        function draw(lines, camera) {
            last = { lines, camera };
            if (!shown())
                return;
            const context = canvas.getContext("2d");
            if (!context)
                return;
            context.setTransform(ratio, 0, 0, ratio, 0, 0);
            context.clearRect(0, 0, width, height);
            context.lineJoin = "round";
            context.lineCap = "round";
            // A dark line is drawn over a band of light ground, as a dashed legend swatch shows
            // it: the map's own dark ground would hide it.
            for (const line of lines) {
                if (line.points.length < 2)
                    continue;
                context.beginPath();
                line.points.forEach(([e, n], k) => { const [x, y] = toCanvas(e, n); if (k)
                    context.lineTo(x, y);
                else
                    context.moveTo(x, y); });
                if (darkLine(line.colour)) {
                    context.strokeStyle = LIGHT_GROUND;
                    context.lineWidth = line.width + 1.6;
                    context.stroke();
                }
                if (line.dashed) {
                    context.setLineDash(DASH.map(k => k * line.width));
                    context.lineCap = "butt";
                }
                context.strokeStyle = line.colour;
                context.lineWidth = line.width;
                context.stroke();
                context.setLineDash([]);
                context.lineCap = "round";
            }
            if (camera) {
                const eyeColour = colour("camera");
                if (camera.footprint.length > 2) {
                    context.beginPath();
                    camera.footprint.forEach(([e, n], k) => { const [x, y] = toCanvas(e, n); if (k)
                        context.lineTo(x, y);
                    else
                        context.moveTo(x, y); });
                    context.closePath();
                    context.fillStyle = faded(eyeColour, 0.18);
                    context.fill();
                    context.strokeStyle = faded(eyeColour, 0.8);
                    context.lineWidth = 1;
                    context.stroke();
                }
                const [ex, ey] = toCanvas(camera.eye[0], camera.eye[1]), [tx, ty] = toCanvas(camera.target[0], camera.target[1]);
                context.beginPath();
                context.setLineDash([3, 3]);
                context.moveTo(ex, ey);
                context.lineTo(tx, ty);
                context.strokeStyle = eyeColour;
                context.lineWidth = 1;
                context.stroke();
                context.setLineDash([]);
                context.beginPath();
                context.moveTo(tx - 4, ty);
                context.lineTo(tx + 4, ty);
                context.moveTo(tx, ty - 4);
                context.lineTo(tx, ty + 4);
                context.strokeStyle = colour("target");
                context.lineWidth = 1.5;
                context.stroke();
                context.beginPath();
                context.arc(ex, ey, 3, 0, 2 * Math.PI);
                context.fillStyle = eyeColour;
                context.fill();
            }
            context.fillStyle = colour("text");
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
            // The panel holding the map was opened: the map as it was last given.
            redraw: () => draw(last.lines, last.camera),
            toCanvas,
        };
    }
    return { create };
})();
