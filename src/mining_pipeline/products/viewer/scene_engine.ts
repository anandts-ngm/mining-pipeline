// scene_engine.js is generated from scene_engine.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* Which engine draws the 3-D view. The owner decided on 4 December 2026 to move the drawing from
   the page's own WebGL code to three.js, in stages, each judged before the next. While the move
   lasts the page draws with its own WebGL unless its address asks for three.js
   (``?engine=three``), which needs WebGL 2; the layer panel, the details, the labels and the
   rest of the page are the same around either, and talk to the engine through SceneEngineApi
   (scene_types.d.ts). */
const SceneEngine = (() => {
    type Name = SceneEngineApi["name"];
    // A browser without WebGL 2 draws with the page's own WebGL, which needs WebGL 1 alone.
    function chosen(search: string = window.location.search): Name {
        const asked = new URLSearchParams(search).get("engine");
        return asked === "three" && typeof WebGL2RenderingContext !== "undefined" ? "three" : "webgl";
    }
    return {chosen};
})();
