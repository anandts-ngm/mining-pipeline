// scene_clouds.js is generated from scene_clouds.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The drone point clouds drawn over the dug trenches (products/scene_clouds): the display copy of
   each cloud the drone photogrammetry pipeline (DPP) delivered, one recorded point in each cube
   of the display spacing, drawn as points in their recorded colours, unlit, as the scene style
   draws every colour it does not light. A cloud's points are read from their files beside the
   page the first time it is shown, never as the page opens, and kept while the page is open; one
   that could not be read is read again once it has been switched off and on.

   Each point is drawn a square as wide as the display spacing seen from where it lies, so close
   up a cloud closes into a surface of its cubes and far off it thins to POINT_PX.least pixels a
   point; it never grows past POINT_PX.most pixels. The slice cuts a cloud as it cuts the rest
   (the engine's materials), a see-through body behind it is hidden by it, and nothing picks it:
   it is a picture of the ground, not a feature with details of its own, which its trench's
   details give. */
const SceneClouds = (() => {
    type Kit = ReturnType<typeof SceneThree.create>["layers"];
    type Points3 = InstanceType<typeof THREE.Points>;
    type Built = {points: Points3[]};
    // The CSS pixels a point is drawn across, at least and at most.
    const POINT_PX = {least: 1.5, most: 48};
    // ``lineView.z`` the device pixels a CSS pixel takes (times a snapshot's scale) and
    // ``linePixel`` the metres a CSS pixel spans a metre from the eye (SceneLines.uniforms, set
    // once a frame), so a point keeps its size on the screen as a line keeps its width.
    const VERTEX = `attribute vec3 colour;uniform vec3 lineView;uniform float linePixel;uniform float spacing;varying vec3 tint;
void main(){tint=colour;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);
 gl_PointSize=clamp(spacing/max(gl_Position.w*linePixel,1e-9),${POINT_PX.least.toFixed(2)},${POINT_PX.most.toFixed(2)})*lineView.z;}`;
    const FRAGMENT = "varying vec3 tint;void main(){gl_FragColor=vec4(tint,1.);}";

    /** A part's points as the engine draws them: its 16-bit steps, read as fractions of 65535,
        placed by the object's own position and scale (``origin`` and the steps' size) under the
        engine's root, which stretches every height by the vertical exaggeration; and its colours
        as fractions of 255. Each is given to the graphics card as it is decoded, four numbers a
        point, of which the shader reads the first three. */
    function partGeometry(part: SceneCloudPart) {
        const steps = new Uint16Array(part.count * 4), colours = new Uint8Array(part.count * 4);
        THREE.MeshoptDecoder.decodeVertexBuffer(new Uint8Array(steps.buffer), part.count, 8, SceneAssets.bytes(part.positions));
        THREE.MeshoptDecoder.decodeVertexBuffer(colours, part.count, 4, SceneAssets.bytes(part.colours));
        const made = new THREE.BufferGeometry();
        made.setAttribute("position", new THREE.BufferAttribute(steps, 4, true));
        made.setAttribute("colour", new THREE.BufferAttribute(colours, 4, true));
        made.computeBoundingSphere();
        return made;
    }

    function create(kit: Kit, clouds: SceneCloud[], origin: Vec3, decoderReady: Promise<void>, changed: () => void) {
        const built = new Map<number, Built | "loading" | "error">();
        function install(k: number, parts: SceneCloudPart[]) {
            const cloud = clouds[k], step = cloud.quantization_step_m, at = cloud.quantization_origin_m;
            const own = {...SceneLines.uniforms, spacing: {value: cloud.spacing_m}};
            // Drawn as a solid is (scene_section's cells): marking the stencil, so the ground is
            // laid over them at its opacity, and again for their depth alone in the see-through
            // pass, so a see-through body behind them is hidden by them.
            const drawn = kit.stencil(kit.material(VERTEX, FRAGMENT, own), kit.MARKED, kit.MARKED);
            const depth = kit.stencil(kit.material(VERTEX, "void main(){gl_FragColor=vec4(0.);}", own, {colorWrite: false}), kit.MARKED, kit.MARKED);
            const points: Points3[] = [];
            for (const part of parts) {
                const shape = partGeometry(part);
                for (const [material, layer] of [[drawn, kit.LAYER.first], [depth, kit.LAYER.ranked]] as const) {
                    const made = new THREE.Points(shape, material);
                    made.position.set(at[0] - origin[0], at[1] - origin[1], at[2] - origin[2]);
                    made.scale.set(step[0] * 65535, step[1] * 65535, step[2] * 65535);
                    kit.add(made, "", kit.ORDER.solid, layer);
                    points.push(made);
                }
            }
            built.set(k, {points});
        }
        function load(k: number) {
            built.set(k, "loading");
            Promise.all([SceneAssets.load<SceneCloudPart[]>(clouds[k].points), decoderReady])
                .then(([parts]) => { if (built.get(k) === "loading") install(k, parts); })
                .catch(() => { built.set(k, "error"); })
                .finally(changed);
        }
        /** Draws the clouds of ``on`` (their places among the scene's clouds) and no other. */
        function sync(on: ReadonlySet<number>) {
            clouds.forEach((_, k) => {
                if (!on.has(k) && built.get(k) === "error") built.delete(k);
                if (on.has(k) && !built.has(k)) load(k);
                const made = built.get(k);
                if (typeof made === "object") for (const points of made.points) points.visible = on.has(k);
            });
        }
        /** Whether cloud ``k``'s points are drawn, on their way, could not be read, or are still in
            their files. */
        function state(k: number): GeometryState {
            const made = built.get(k);
            return made === undefined ? "idle" : typeof made === "object" ? "ready" : made;
        }
        return {sync, state};
    }

    /** Where the ground is cut open over cloud ``cloud``'s footprint while it is shown, in the
        legs the trenches' cut takes (TRENCH_CUT_GLSL): each row's stretches inside the footprint,
        a leg along its middle line half the row's height either side, in the scene's
        coordinates. */
    function cutLegs(cloud: SceneCloud, origin: Vec3) {
        const half = cloud.cut.row_m / 2, legs: number[][] = [];
        for (const [y, ...xs] of cloud.cut.rows)
            for (let k = 0; k + 1 < xs.length; k += 2) legs.push([xs[k] - origin[0], y - origin[1], xs[k + 1] - origin[0], y - origin[1], half]);
        return legs;
    }

    return {create, cutLegs, POINT_PX};
})();
