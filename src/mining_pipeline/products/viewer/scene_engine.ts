// scene_engine.js is generated from scene_engine.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* Which engine draws the 3-D view. The owner decided on 4 December 2026 to move the drawing from
   the page's own WebGL code to three.js, in stages, each judged before the next. Since the two
   were compared on every licence's view (7 December 2026) the page draws with three.js wherever
   the browser has WebGL 2, and with its own WebGL only where its address asks for it
   (``?engine=webgl``) or WebGL 2 is missing; the layer panel, the details, the labels and the
   rest of the page are the same around either, and talk to the engine through SceneEngineApi
   (scene_types.d.ts). */
const SceneEngine = (() => {
    type Name = SceneEngineApi["name"];
    // A browser without WebGL 2 draws with the page's own WebGL, which needs WebGL 1 alone.
    function chosen(search: string = window.location.search): Name {
        const asked = new URLSearchParams(search).get("engine");
        return asked !== "webgl" && typeof WebGL2RenderingContext !== "undefined" ? "three" : "webgl";
    }
    return {chosen};
})();
