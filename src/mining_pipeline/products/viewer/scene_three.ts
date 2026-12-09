// scene_three.js is generated from scene_three.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The 3-D view, drawn by three.js (the global THREE of vendor_three.js), the move the owner
   decided on 4 December 2026: the ground with its image, cut open over the trenches shown, the
   shells and the deposit bodies with their glow, the sections, sample markers and trenches with
   their rims, the drill holes with their logs, core pXRF tracks and stretches inside the deposit
   bodies, the ground images drawn from their values with their contours, the geological surfaces,
   the ground grid, the floor, the MVI arrows and the depth droppers, the outlines on the ground,
   the slice, the measured line, the sketched holes and where a line crosses the bodies shown,
   picking, and an outline round the feature whose details are open;
   the solids lit and shaded as the colour study of that day proposed, with their ambient
   occlusion and feature outlines, see-through shells and isolation's ghosts, and the ground at
   any opacity. The page around it (scene_page) keeps the layer tree, the legend, the camera, the
   labels and the details, and reads no layer's geometry for itself.

   It draws from the page's reading of the scene document and with the GLSL the rest of the view
   holds: every line, a hole's trace far off, the outlines, the boundary, the trenches' lines and
   rims, the frame and the measured line (SceneLines), a hole's logs and tracks
   (SceneDrillLogs.GLSL), the dots of a part beyond the depth of investigation, the sample
   markers' growth far off and the trenches' cut in the ground (ThreeEngineOptions), the soft
   light, rims and order of see-through shells, haze, sky and the ground's light from several
   sides (SceneLook, each a switch under Display), the ambient occlusion's taps and blur
   (SceneOcclusion), the plain light of markers and the solids' feature edges (SceneShading); its
   fixed colours are the scene style's
   (color_ramps.scene_style). Positions are scene-relative and in true metres; one group
   stretches every height by the vertical exaggeration, so the camera's matrices are those the
   page works out (SceneCamera). The solids are lit in linear light and write sRGB themselves;
   every other shader works in sRGB, as the legends hold their colours, and three.js writes the
   result to the canvas unconverted (an output colour space of linear sRGB is three.js's "no
   conversion"); ground images are read as they are stored. So a colour drawn unlit is its
   legend's colour exactly. Every surface is drawn from both sides: the faces of a shell contoured
   from a model turn either way. Edges are smoothed by the canvas's multisampling. */
const SceneThree = (() => {
    type Mesh3 = InstanceType<typeof THREE.Mesh>;
    type Material3 = InstanceType<typeof THREE.ShaderMaterial>;
    type Lambert3 = InstanceType<typeof THREE.MeshLambertMaterial>;
    type Lines3 = InstanceType<typeof THREE.LineSegments>;
    type Target3 = import("three").WebGLRenderTarget;
    type Object3 = Mesh3 | Lines3 | InstanceType<typeof THREE.Line>;
    type Uniform = {value: unknown};

    // The stencil's bits. MARKED where a solid, a see-through body or a solid's outline is
    // drawn, which the ground is laid over at the ground opacity over solids; HALO where a
    // glowing body's halo faces the eye unhidden by any solid in front of it; GLOWING where the
    // glowing body itself is drawn, which its halo leaves alone. HOLE where a drill hole is
    // drawn, which the ground leaves to it, so a hole shows whole through the ground. SELECTED
    // where the feature whose details are open lies on the screen, which its outline goes round.
    const MARKED = 1, HALO = 2, GLOWING = 4, HOLE = 8, SELECTED = 16;
    // A frame is drawn in renderings, each drawing the objects of its layer (redraw). ``first``:
    // the backdrop, the solids, the marks the see-through bodies leave in the stencil, the halos'
    // marks and the solids' feature outlines. Then the see-through bodies, drawn apart, are laid
    // over them. ``last``: the holes, the ground, the halos, the lines on the ground, the
    // see-through ground and the outline of the feature whose details are open. ``solids``: the
    // solids again, for their depth alone and without their ranks' steps (the ambient
    // occlusion's); ``ranked``: the solids again, for their depth and marks alone, with their
    // ranks' steps as the frame draws them (the see-through pass's); ``see``: the see-through
    // bodies, and the ground over the solids while any is shown; ``walls``: the geological
    // surfaces again, which hide a see-through body behind them as the solids do but cast no
    // ambient occlusion; ``front``: the trenches' channels again, which hide a
    // see-through surface behind them too, drawn from the side they are seen from alone and
    // marking nothing.
    const LAYER = {first: 0, last: 1, solids: 2, see: 3, walls: 4, front: 5, ranked: 6};
    // The order things are drawn in within a rendering. three.js draws every opaque object
    // before any blended one, each by this order. The halos' stencil is set after the solids and
    // before the ground, so only a solid hides a halo; the ground over the solids, the halos and
    // the lines are blended after the opaque ground, the lines after them so nothing fades them;
    // below full opacity the ground is laid over the lines and the halos after it; the mark round the feature whose details are open last of all, its rim over its
    // line.
    const ORDER = {backdrop: -10, solid: 0, mark: 1, haloMask: 2, edges: 3, holes: 4, ground: 5, groundOver: 6, haloGlow: 7, lines: 8,
        groundDepth: 9, groundSee: 10, haloSee: 11, selectedMask: 12, selectedLine: 13, selectedRim: 14};
    // The light of the solids (the colour study of 4 December 2026): matte, as three.js's Lambert
    // material is (no highlight), lit in linear light by a key light of KEY carried with the camera
    // from the viewer's upper right (SceneShading.KEY_LIGHT) and a neutral hemisphere light of
    // SKY above and GROUND below, their strengths SceneLook.LIGHT's, hard or soft as the reader
    // asks. A face square to the key light whose sky share is 0.8 takes exactly its colour
    // (0.5 + 0.3 + 0.25 x 0.8 = 1 hard, 0.3 + 0.5 + 0.25 x 0.8 soft), and a face lit head-on
    // takes its swatch's colour from a level to a plan view within 1.2 CIEDE2000. The light is written as sRGB with
    // no tone mapping: three.js's NeutralToneMapping moves a swatch lit head-on by up to 7.6
    // CIEDE2000 and an unlit colour by up to 7.0, and the shoulder of the Khronos PBR Neutral
    // tone mapper from 0.9 moves the brightest swatches by up to 1.3 even under exactly that
    // light. three.js's lights are
    // physical: a Lambert surface reflects its colour over pi of what falls on it, so each
    // strength is given times pi.
    // The solids' ambient occlusion (SceneOcclusion) is mixed into their light at
    // SceneLook.OCCLUSION, or SceneLook.SOFT_OCCLUSION under the soft light. Their silhouettes
    // are not darkened: their feature outlines (``edges``) draw them where the reader asks.
    // The pixels a pick reaches beyond a hole's trace or an outline: a disc of 4 pixels about the
    // pointer.
    const PICK_PX = 4;
    // The mark round the feature whose details are open, outside its silhouette, in two tones
    // (the view's drawing standard, color_ramps.SELECTION_RIM_COLOUR and
    // SELECTION_ACCENT_COLOUR, the scene style's selection_rim and selection_line): a rim OUTLINE_RIM_PX pixels wide in Blueprint's black against
    // the silhouette, and outside it a line OUTLINE_PX pixels wide in Blueprint's blue 4 (the
    // page's --bp-blue-4). No one colour reads on every fill: blue 4 lies 3.6 CIEDE2000 from the
    // pyritic silicified replacement's blue and 7 to 13 from some shell colours, where the dark
    // rim stands out; the light line reads on the dark backdrop, where the rim would not. Both
    // are drawn opaque: an outline added to the picture (three.js's OutlinePass) whitens wherever
    // it crosses a bright body, and white says glow.
    const OUTLINE_PX = 3, OUTLINE_RIM_PX = 1.5;
    const PLAIN_VERTEX = "void main(){gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}";
    // A surface pushed out along its normals by ``inflate`` pixels: a glowing body's halo and the
    // outline round the feature whose details are open.
    const INFLATED_VERTEX = `uniform float vexag;uniform float pxm;uniform float inflate;varying vec3 vn;varying vec3 vpos;
void main(){vec4 world=modelMatrix*vec4(position,1.);vec3 n=normalize(vec3(normal.xy,normal.z/vexag));vec3 q=world.xyz+n*inflate*length(cameraPosition-world.xyz)*pxm;vec4 seen=viewMatrix*vec4(q,1.);vpos=seen.xyz;vn=mat3(viewMatrix)*n;gl_Position=projectionMatrix*seen;}`;
    // A full-screen pass: one triangle covering the view, in clip space.
    const PASS_VERTEX = "attribute vec3 position;void main(){gl_Position=vec4(position.xy,0.,1.);}";
    // A solid's feature edges (SceneShading.featureEdges), each drawn while it is a crease, a
    // border or on the silhouette, a little nearer the eye than the faces it borders
    // (SceneShading.OUTLINE_PULL).
    const EDGE_VERTEX = `attribute vec3 na;attribute vec3 nb;attribute float always;uniform float vexag;varying float keep;
void main(){vec4 e=modelViewMatrix*vec4(position,1.);vec3 a=(viewMatrix*vec4(na.xy,na.z/vexag,0.)).xyz,b=(viewMatrix*vec4(nb.xy,nb.z/vexag,0.)).xyz;
 keep=always>.5||dot(a,e.xyz)*dot(b,e.xyz)<=0.?1.:0.;gl_Position=projectionMatrix*vec4(e.xyz*${(1 - SceneShading.OUTLINE_PULL).toFixed(6)},1.);}`;
    const toLinear = (c: number) => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;

    let patched = false;

    // The canvas's WebGL 2 context as three.js draws with it: multisampled, so the edges of what
    // it draws are smoothed, with a stencil for the masks above, and opaque, as the backdrop fills
    // every pixel. Null where the browser gives none, and the page then says it cannot draw the
    // view.
    function context(canvas: HTMLCanvasElement) {
        return canvas.getContext("webgl2", {alpha: false, antialias: true, depth: true, stencil: true, premultipliedAlpha: true, preserveDrawingBuffer: false, powerPreference: "high-performance"});
    }

    function create(o: ThreeEngineOptions) {
        if (!patched) {
            // Picking reads every surface through its bounding volume hierarchy (three-mesh-bvh).
            THREE.Mesh.prototype.raycast = THREE.acceleratedRaycast;
            THREE.BufferGeometry.prototype.computeBoundsTree = THREE.computeBoundsTree;
            THREE.BufferGeometry.prototype.disposeBoundsTree = THREE.disposeBoundsTree;
            patched = true;
        }
        const S = o.scene, O = S.origin, canvas = o.canvas;
        const GLOW = `vec3(${o.style.glow.map(SceneShading.number).join(",")})`;
        const renderer = new THREE.WebGLRenderer({canvas, context: o.context});
        renderer.outputColorSpace = THREE.LinearSRGBColorSpace;
        renderer.setPixelRatio(window.devicePixelRatio || 1);
        // Whether the device draws into half-float targets, which the see-through pass adds up its
        // colours in. Without it the see-through bodies, surfaces, sections and markers are drawn
        // opaque (seeThrough). The stencil needs no such target, so the ground is still laid over
        // them and over the solids at the ground opacity over solids.
        const blended = !!(o.context.getExtension("EXT_color_buffer_float") || o.context.getExtension("EXT_color_buffer_half_float"));
        // A frame is several renderings (redraw), cleared once; what it draws is counted over all
        // of them.
        renderer.autoClear = false;
        renderer.info.autoReset = false;
        const scene = new THREE.Scene(), root = new THREE.Group();
        scene.add(root);
        const camera = new THREE.PerspectiveCamera();
        camera.matrixAutoUpdate = false;
        camera.matrixWorldAutoUpdate = false;
        let frame: SceneCameraFrame | null = null;

        // The uniforms every material shares, set once a frame: the page's view (SceneDrillLogs
        // reads eye, right and pxm), the world's up, east and north in view space, and the dots
        // of a part beyond the depth of investigation (stipple) and of a dotted outline (dots),
        // whose sizes on the screen follow the metres a pixel spans.
        const shared = {
            vexag: {value: 1}, pxm: {value: 0}, eye: {value: [0, 0, 1]}, right: {value: [1, 0, 0]},
            up: {value: [0, 0, 1]}, east: {value: [1, 0, 0]}, north: {value: [0, 1, 0]},
            stipple: {value: [1, 0, 1, o.stipple.px]},
            unprojection: {value: camera.projectionMatrixInverse},
            // How the view looks (SceneLook.GLSL), set from ``appearance`` each frame, and where
            // the ground is cut open over the body in focus (east, north, radius, 1 while it is).
            look: {value: [0, 0, 0, 0]}, lookHaze: {value: [1, 2, 0]}, lookHorizon: {value: [0, 0, 0]}, lookPivot: {value: 1},
            focusCut: {value: [0, 0, 0, 0]},
        };
        // The reader's switches under Display (SceneLook), which the page sets (``look``).
        const appearance: typeof SceneLook.DEFAULTS = {...SceneLook.DEFAULTS};
        // The solids' ambient occlusion this frame, which their material reads at each pixel
        // (occlusionPasses): its half-resolution texture and size, and the near plane and the
        // logarithmic depth span its depth keys are taken over; ``occlusionOn`` 0 for none.
        const occlusion = {occlusion: {value: null as unknown}, occlusionLow: {value: [1, 1]}, occlusionNear: {value: 1}, occlusionSpan: {value: 1}, occlusionOn: {value: 0}, occlusionTile: {value: [0, 0, 1]},
            occlusionShare: {value: SceneLook.SOFT_OCCLUSION}};
        // The see-through pass in progress (seeThroughPasses): 1 accumulates, 2 reveals, 0 draws.
        const seePass = {value: 0};
        // The slice cuts away what lies beyond its planes (``clip``: three.js's clipping planes,
        // which its own materials, the solids', honour by themselves). A shader of the engine's own
        // takes them unless ``settings.clipping`` is false (a pass over the whole screen): each
        // vertex's place in front of the eye is worked back from where it is drawn on the screen,
        // whatever moved it there (a hole's trace widened, a marker grown far off), and a fragment
        // beyond a plane is discarded.
        function material(vertexShader: string, fragmentShader: string, own: Record<string, Uniform>, settings: Partial<Material3> = {}) {
            const clips = settings.clipping !== false;
            const made = new THREE.ShaderMaterial({
                vertexShader: clips ? `#include <clipping_planes_pars_vertex>\nuniform mat4 unprojection;\n${vertexShader.replace(/}\s*$/, "\n#if NUM_CLIPPING_PLANES > 0\n{vec4 seenAt=unprojection*gl_Position;vClipPosition=-seenAt.xyz/seenAt.w;}\n#endif\n}")}` : vertexShader,
                fragmentShader: clips ? `#include <clipping_planes_pars_fragment>\n${fragmentShader.replace(/void main\(\)\s*\{/, "void main(){\n#include <clipping_planes_fragment>\n")}` : fragmentShader,
                uniforms: {...shared, ...own}, side: THREE.DoubleSide, clipping: clips,
            });
            Object.assign(made, settings);
            return made;
        }
        // Stencil: ``ref`` written to the bits of ``writeMask`` wherever a fragment is drawn, and
        // drawn only where the bits of ``funcMask`` compare to ``ref`` by ``func``.
        function stencil<M extends Material3 | Lambert3>(made: M, ref: number, writeMask: number, func?: M["stencilFunc"], funcMask = 0xff) {
            made.stencilWrite = true; made.stencilRef = ref; made.stencilWriteMask = writeMask; made.stencilFuncMask = funcMask;
            if (func !== undefined) made.stencilFunc = func;
            if (writeMask) made.stencilZPass = THREE.ReplaceStencilOp;
            return made;
        }
        // Drawn ``steps`` steps of the depth buffer farther from the camera (none at 0), so the
        // coincident faces of nested shells show in the order of their ranks (ThreeEngineOptions
        // rank): the depth slope's share covers a face seen at a slant, the constant one a face
        // seen square on.
        function behind<M extends Material3 | Lambert3>(made: M, steps: number) {
            made.polygonOffset = steps > 0; made.polygonOffsetFactor = steps; made.polygonOffsetUnits = steps;
            return made;
        }
        // The materials drawn in the see-through pass, whose blending each of its two passes sets;
        // without ``blended``, drawn opaque into the frame after the solids (redraw).
        const seeMaterials = new Set<Material3 | Lambert3>();
        function seeThrough<M extends Material3 | Lambert3>(made: M) {
            Object.assign(made, blended ? {transparent: true, depthWrite: false, blending: THREE.CustomBlending} : {blending: THREE.NoBlending});
            seeMaterials.add(made);
            return made;
        }
        // The colour a see-through pass writes (``transparencyPass``): its colour times its
        // opacity and its opacity to accumulate (1), its opacity to reveal by (2), or the colour
        // itself (0).
        // A shell's or a geological surface's is weighted, accumulated, by how near it lies
        // (SceneLook's order, orderWeight, read at the fragment's depth in front of the eye; its
        // shader holds SceneLook.GLSL); the ground's and a section's weigh one.
        const seeOutput = (weight: string) => `gl_FragColor=transparencyPass==1?vec4(rgb*a,a)*${weight}:transparencyPass==2?vec4(a):vec4(rgb,a);`;
        const SEE_OUTPUT = seeOutput("1."), SHELL_SEE_OUTPUT = seeOutput("orderWeight(1./gl_FragCoord.w,a)");
        const local = (v: ArrayLike<number>) => { const out = new Float32Array(v.length); for (let i = 0; i < v.length; i++) out[i] = v[i] - O[i % 3]; return out; };
        function geometry(positions: Float32Array, normals?: ArrayLike<number> | null, index?: ArrayLike<number> | null, uvs?: ArrayLike<number> | null) {
            const made = new THREE.BufferGeometry();
            made.setAttribute("position", new THREE.BufferAttribute(positions, 3));
            if (normals) made.setAttribute("normal", new THREE.BufferAttribute(normals instanceof Float32Array ? normals : new Float32Array(normals), 3));
            if (uvs) made.setAttribute("uv", new THREE.BufferAttribute(uvs instanceof Float32Array ? uvs : new Float32Array(uvs), 2));
            if (index) made.setIndex(new THREE.BufferAttribute(index instanceof Uint32Array ? index : new Uint32Array(index), 1));
            made.computeBoundingSphere();
            return made;
        }
        // An object in the scene, in the renderings of ``layers`` (the first by default), keyed by
        // the details it opens ("" for none) and drawn in its rendering at ``order``.
        function keyed<T extends Object3>(object: T, key: string, order: number, ...layers: number[]) {
            object.userData.key = key; object.renderOrder = order;
            object.layers.disableAll();
            for (const layer of layers.length ? layers : [LAYER.first]) object.layers.enable(layer);
            root.add(object);
            return object;
        }
        const pickable = (key: string | undefined) => !!key && /^(body|beyond|geology|ground|textured|trench|section)(:|$)/.test(key);

        // The backdrop: the scene style's gradient from slate at the top of the view to a dark
        // foot (backdrop_top and backdrop_bottom), behind everything and writing no depth.
        // ``rows`` places a tile of a snapshot (tileRow) in the frame: the frame's height at the
        // tile's middle and the tile's share of the frame's height; (0, 1) on the screen.
        const fullScreen = () => geometry(new Float32Array([-1, -1, 0, 3, -1, 0, -1, 3, 0]));
        // With the sky (SceneLook.SKY_GLSL) the gradient lightens toward the horizon where the
        // eye's ray through the pixel runs near level (``rise``, its upward share).
        const backdropRows = {value: [0, 1]};
        const backdrop = new THREE.Mesh(fullScreen(),
            material("uniform vec2 rows;uniform mat4 unprojection;varying float t;varying vec3 ray;void main(){t=(rows.x+position.y*rows.y)*.5+.5;vec4 r=unprojection*vec4(position.xy,1.,1.);ray=(vec4(r.xyz/r.w,0.)*viewMatrix).xyz;gl_Position=vec4(position.xy,1.,1.);}",
                `uniform vec3 top;uniform vec3 foot;varying float t;varying vec3 ray;${SceneLook.GLSL}${SceneLook.SKY_GLSL}void main(){gl_FragColor=vec4(skyAt(mix(foot,top,t),normalize(ray).z),1.);}`,
                {top: {value: o.style.backdrop_top}, foot: {value: o.style.backdrop_bottom}, rows: backdropRows}, {depthTest: false, depthWrite: false, clipping: false}));
        backdrop.frustumCulled = false; backdrop.renderOrder = ORDER.backdrop; scene.add(backdrop);

        // The lights. The key light's direction is set from the camera each frame (setCamera); the
        // hemisphere's sky is the world's up. Both light every rendering's Lambert materials.
        const keyLight = new THREE.DirectionalLight(0xffffff, 1), skyLight = new THREE.HemisphereLight(0xffffff, 0xffffff, 1);
        skyLight.position.set(0, 0, 1);
        for (const light of [keyLight, skyLight]) { light.layers.enableAll(); scene.add(light); }
        // The lights' strengths and the shared look as ``appearance`` asks, set each frame.
        function syncLook() {
            const L = appearance.soft ? SceneLook.LIGHT.soft : SceneLook.LIGHT.hard;
            keyLight.intensity = L.key * Math.PI; skyLight.intensity = L.sky * Math.PI;
            skyLight.groundColor.setRGB(L.ground / L.sky, L.ground / L.sky, L.ground / L.sky);
            occlusion.occlusionShare.value = appearance.soft ? SceneLook.SOFT_OCCLUSION : SceneLook.OCCLUSION;
            const u = SceneLook.uniforms(appearance, frame?.distance ?? 1, o.style.backdrop_top);
            shared.look.value = u.look; shared.lookHaze.value = u.lookHaze; shared.lookHorizon.value = u.lookHorizon; shared.lookPivot.value = u.lookPivot;
        }

        // ------------------------------------------------------------------ the ground
        const G = o.ground, drapes = o.valueDrape;
        let groundShown = true, groundAlpha = 1, groundImage = -1, shadeDrapes = false, loading = 0;
        // Every surface is read with meshoptimizer's decoder, whose WebAssembly compiles as the
        // page opens (o.decoderReady); the frame drawn meanwhile is drawn again once it is ready.
        let decoding = false;
        o.decoderReady.then(() => { decoding = true; o.changed(); }, () => undefined);
        // A layer's geometry once it can be read. One written into the page waits for the decoder
        // alone (null until it is ready), and every such layer is installed in the one frame drawn
        // then: a promise of its own would draw the whole view again as each of a view's hundreds
        // of surfaces arrived, which once made Nudengiin Khar's view a second slower to open. One
        // in a file beside the page is read once the file has loaded and been verified and the
        // decoder is ready.
        function readable<T extends {geometry?: SceneAssetReference}>(record: T): T | Promise<T> | null {
            if (!record.geometry) return decoding ? record : null;
            return Promise.all([SceneAssets.load<SceneLayerGeometry>(record.geometry), o.decoderReady]).then(([g]) => ({...record, ...g}));
        }
        type Ground = {opaque: Mesh3; over: Mesh3; overSee: Mesh3; depth: Mesh3; see: Mesh3; shape: string};
        let ground: Ground | null = null;
        // A ground image on the graphics card: its picture, and where the ground draws it from its
        // values (SceneValueDrape), its values and its palette's table. Each is read while it is
        // the image shown and let go once it is not, or while the ground is not drawn.
        type Picture = {map: InstanceType<typeof THREE.Texture>; values: InstanceType<typeof THREE.DataTexture> | null; ramp: InstanceType<typeof THREE.DataTexture> | null};
        const pictures = new Map<number, Picture | "loading" | "error">(), pictureLoads = new Map<number, object>();
        // The ground is not drawn over a trench shown, so its channel shows open: the page's
        // TRENCH_CUT_GLSL, reading the byte textures the page lays the trenches' legs in
        // (syncCut). Before any trench is shown each holds one texel, and cutGrid.w 0 leaves
        // nothing out.
        const T = o.trenches;
        const byteTexture = (image: ByteImage) => { const made = new THREE.DataTexture(image.data, image.width, image.height); made.needsUpdate = true; return made; };
        const noCut = () => byteTexture({width: 1, height: 1, data: new Uint8Array(4)});
        const cut = {cutCells: {value: noCut()}, cutList: {value: noCut()}, cutSegs: {value: noCut()}, cutGrid: {value: [0, 0, 1, 0]}, cutSize: {value: [1, 1, 1, 1]}, cutRows: {value: 1}};
        // What the ground draws, shared by its five materials: its image over its extent (``box``,
        // west, south, east, north), edged where its opacity reaches one half (``edge``, a surface
        // image's, imageTexture), drawn from its values with its contours (``vd``,
        // SceneValueDrape's shader), and shaded by the light, image and all (``shade``, the
        // reader's switch), else its relief alone by the sun. Without terrain (``onTerrain`` 0)
        // there is no relief beneath the image, so what it leaves clear is left clear.
        const look = {map: {value: null as unknown}, hasMap: {value: 0}, box: {value: [0, 0, 1, 1]}, edge: {value: 0}, shade: {value: 0}, onTerrain: {value: G ? 1 : 0}};
        const drape = {vdOn: {value: 0}, vdValues: {value: null as unknown}, vdRamp: {value: null as unknown}, vdSize: {value: [1, 1, 1, 1] as number[]}, vdStretch: {value: [0, 0] as number[]},
            vdLevels: {value: new Float32Array(SceneValueDrape.MOST_LEVELS * 4) as Float32Array}, vdCount: {value: 0}, vdWidths: {value: [0, 0, 0, 0] as number[]}, vdColour: {value: [0, 0, 0] as number[]},
            vdHeavier: {value: [0, 0, 0] as number[]}, vdHalo: {value: [0, 0, 0, 0] as number[]}, vdDash: {value: [1, 1, 1, 1] as number[]}};
        // The ground's normal is taken at the vertical exaggeration (its height's slope stretched by
        // it); its image is read north row first, as it is stored.
        const GROUND_VERTEX = "uniform float vexag;varying vec3 wp;varying vec3 gn;varying vec3 vn;void main(){vec4 world=modelMatrix*vec4(position,1.);wp=vec3(world.xy,world.z/vexag);gn=vec3(normal.xy,normal.z/vexag);vn=normalMatrix*normal;gl_Position=projectionMatrix*viewMatrix*world;}";
        const relief = o.relief;
        const GROUND_FRAGMENT = `${T.glsl}
${SceneValueDrape.SHADER}
${SceneShading.PLAIN_GLSL}
${SceneLook.GLSL}
${SceneLook.GROUND_GLSL}
uniform sampler2D map;uniform int hasMap;uniform vec4 box;uniform int edge;uniform int shade;uniform int onTerrain;uniform vec3 relief;uniform vec3 sun;uniform float alpha;uniform int transparencyPass;uniform vec4 focusCut;varying vec3 wp;varying vec3 gn;varying vec3 vn;
void main(){if(inCut(wp.xy))discard;if(focusCut.w>.5&&distance(wp.xy,focusCut.xy)<focusCut.z)discard;vec2 uv=vec2((wp.x-box.x)/(box.z-box.x),1.-(wp.y-box.y)/(box.w-box.y));vec4 c=vec4(0.);
 if(hasMap==1){c=texture2D(map,uv);if(c.a>0.)c.rgb/=c.a;if(uv.x<0.||uv.x>1.||uv.y<0.||uv.y>1.)c=vec4(0.);}
 if(vdOn==1)c=valueDrape(c,uv,wp);
 if(edge==1)c.a=c.a<.5?0.:1.;
 vec3 ground=relief;if(shade==0)ground*=${relief.shadow.toFixed(3)}+${(1 - relief.shadow).toFixed(3)}*(look.w>.5?groundSuns(gn):max(dot(normalize(gn),sun),0.));
 vec3 rgb=onTerrain==1?mix(ground,c.rgb,c.a):c.rgb;if(shade==1)rgb*=plainLight(vn);rgb=hazed(rgb,1./gl_FragCoord.w);
 float a=onTerrain==1?alpha:alpha*c.a;if(a<=0.)discard;${SEE_OUTPUT}}`;
        // The ground's shape: the page's ground mesh over the terrain (its nodes, normals and the
        // cells the terrain covers), each image drawn over its extent and the relief beyond it;
        // without terrain, the image shown lying flat over its extent at the ground's RL, and
        // nothing where none is shown. ``key`` says what it covers, so it is made again only when
        // that changes.
        function groundShape(): {key: string; make: () => Mesh3["geometry"]} | null {
            if (G) return {key: "terrain", make: () => {
                const index: number[] = [];
                for (let j = 0; j < G.ny - 1; j++) for (let i = 0; i < G.nx - 1; i++) {
                    if (!G.supported[j * (G.nx - 1) + i]) continue;
                    const a = j * G.nx + i, b = a + 1, c = a + G.nx, d = c + 1;
                    index.push(a, b, d, a, d, c);
                }
                const nodes = G.nodes();
                return geometry(local(nodes.positions), nodes.normals, index);
            }};
            const ex = groundImage >= 0 ? S.surfaces![groundImage].extent : null, z = o.flat;
            if (!ex || !(ex[2] > ex[0] && ex[3] > ex[1])) return null;
            return {key: ex.join(","), make: () => geometry(local([ex[0], ex[1], z, ex[2], ex[1], z, ex[0], ex[3], z, ex[2], ex[3], z]), [0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1], [0, 1, 3, 0, 3, 2])};
        }
        const groundMeshes = (made: Ground) => [made.opaque, made.over, made.overSee, made.depth, made.see];
        function buildGround(shape: Mesh3["geometry"], key: string): Ground {
            const make = (pass: Uniform = {value: 0}) => material(GROUND_VERTEX, GROUND_FRAGMENT,
                {...look, ...drape, ...cut, relief: {value: o.style.relief}, sun: {value: relief.sun}, alpha: {value: 1}, transparencyPass: pass});
            // The ground is drawn where nothing is beneath it at the ground opacity, opaque at full
            // opacity; below it, its depth goes first, alone, so that where a ridge hides a valley
            // only the ridge is laid over what lies behind, and it is laid over the lines beneath
            // it, a little behind its own depth so the lines laid on it stay in front. Over the
            // solids beneath it (the MARKED pixels) it is laid at the ground opacity over
            // solids times the ground opacity, so they show through it: in the see-through pass
            // while a see-through body is shown, so the two are composed in no order. A hole's
            // pixels are left to the hole.
            const open = (made: Material3) => behind(stencil(made, 0, 0, THREE.EqualStencilFunc, MARKED | HOLE), 1);
            const opaque = keyed(new THREE.Mesh(shape, open(make())), "ground", ORDER.ground, LAYER.last);
            const depth = keyed(new THREE.Mesh(shape, Object.assign(open(make()), {colorWrite: false, transparent: true})), "", ORDER.groundDepth, LAYER.last);
            const see = keyed(new THREE.Mesh(shape, Object.assign(open(make()), {transparent: true, depthWrite: false})), "ground", ORDER.groundSee, LAYER.last);
            const overMaterial = Object.assign(stencil(make(), MARKED, 0, THREE.EqualStencilFunc, MARKED | HOLE), {transparent: true, depthWrite: false});
            const over = keyed(new THREE.Mesh(shape, overMaterial), "", ORDER.groundOver, LAYER.last);
            const overSee = keyed(new THREE.Mesh(shape, seeThrough(stencil(make(seePass), MARKED, 0, THREE.EqualStencilFunc, MARKED))), "", ORDER.groundOver, LAYER.see);
            return {opaque, over, overSee, depth, see, shape: key};
        }
        const anisotropy = Math.min(16, renderer.capabilities.getMaxAnisotropy()), mostTexture = renderer.capabilities.maxTextureSize;
        // How a ground image is filtered. Close up, as its record says (image_kinds.ImageKind.
        // texture_filter; on a page written before the record held it, a picture linearly and
        // data by nearest pixel): a data image by nearest pixel, each screen
        // pixel taking the colour of the image pixel it falls in, so every cell of its source shows
        // whole and none is blended with its neighbours; a picture of the ground (``image_kind``
        // ``picture``: the hillshade, a natural colour) is context, not data, and is magnified
        // linearly; a surface (``image_kind`` ``surface``: the deposit maps, the zonation's
        // surfaces and the magnetic grids, the owner's decisions of 2 December 2026) is magnified
        // linearly between its pixels too, which are its cells' centres, and the ground draws its
        // edge where its opacity reaches one half, the edge of its mapped cells (``edge``), so its
        // colours never fade over the cells it leaves clear. Far off, a continuous image is
        // filtered between mipmap levels and anisotropically when seen at a slant; a class image
        // is read by its nearest pixel throughout, without mipmaps, so its classes never blend.
        // Its colours are stored times their opacity, so a clear pixel adds no colour to those
        // filtered with it, and the shader divides the opacity out again.
        function imageTexture(record: SceneSurface, image: HTMLImageElement) {
            const texture = new THREE.Texture(image), linear = (record.interpolation ?? (record.image_kind === "picture" ? "linear" : "nearest")) === "linear";
            texture.flipY = false; texture.premultiplyAlpha = true;
            texture.magFilter = linear ? THREE.LinearFilter : THREE.NearestFilter;
            texture.minFilter = record.classes ? THREE.NearestFilter : THREE.LinearMipmapLinearFilter;
            texture.generateMipmaps = !record.classes;
            texture.anisotropy = record.classes ? 1 : anisotropy;
            return uploadedOnce(texture, image);
        }
        // An image's pixels are let go once three.js has copied them to the graphics card, so a
        // large image is not held decoded in the page beside its copy there. The texture is never
        // uploaded again: a lost graphics context opens the page anew.
        function uploadedOnce(texture: InstanceType<typeof THREE.Texture>, image: HTMLImageElement) {
            texture.onUpdate = () => { image.onload = image.onerror = null; image.removeAttribute("src"); };
            texture.needsUpdate = true;
            return texture;
        }
        // A surface drawn from its values (SceneValueDrape.prepare): its picture far off, mipmapped;
        // its values, two bytes a cell in red (the low byte) and green, read by nearest texel; and
        // its palette's table, read linearly between its colours. A grid larger than the device
        // takes has its picture alone.
        function valuesTexture(index: number, record: SceneSurface, cells: Parameters<typeof drapes.prepare>[2]): Picture {
            const prepared = drapes.prepare(index, record, cells, mostTexture), far = prepared.picture;
            const map = new THREE.DataTexture(far.pixels, far.w, far.h);
            Object.assign(map, {magFilter: THREE.LinearFilter, minFilter: THREE.LinearMipmapLinearFilter, generateMipmaps: true, anisotropy, needsUpdate: true});
            if (!prepared.steps) return {map, values: null, ramp: null};
            const values = new THREE.DataTexture(prepared.steps, cells.width, cells.height, THREE.RGFormat);
            Object.assign(values, {unpackAlignment: 1, needsUpdate: true});
            const colours = new Uint8Array(SceneValueDrape.RAMP_SIZE * 4);
            for (let k = 0; k < SceneValueDrape.RAMP_SIZE; k++) colours.set([prepared.ramp[3 * k], prepared.ramp[3 * k + 1], prepared.ramp[3 * k + 2], 255], 4 * k);
            const ramp = new THREE.DataTexture(colours, SceneValueDrape.RAMP_SIZE, 1);
            Object.assign(ramp, {magFilter: THREE.LinearFilter, minFilter: THREE.LinearFilter, needsUpdate: true});
            return {map, values, ramp};
        }
        // The picture of ground image ``index``, read the first time it is shown; null until it
        // has arrived, or where it could not be read.
        function pictureOf(index: number): Picture | null {
            const known = pictures.get(index);
            if (known) return typeof known === "object" ? known : null;
            const record = S.surfaces?.[index];
            if (!record) return null;
            const token = {};
            pictures.set(index, "loading"); pictureLoads.set(index, token); loading++;
            // A picture let go while it loaded (another image shown, or the ground hidden) is not
            // made, nor its image decoded if its file arrives after.
            const wanted = () => pictureLoads.get(index) === token;
            const finish = (make: (() => Picture) | null) => {
                loading--;
                if (wanted()) {
                    pictureLoads.delete(index);
                    try { pictures.set(index, make ? make() : "error"); } catch { drapes.release(index); pictures.set(index, "error"); }
                }
                o.changed();
            };
            if (drapes.drawn(record)) drapes.load(record).then(cells => finish(() => valuesTexture(index, record, cells)), () => finish(null));
            else if (record.image) SceneAssets.load<string>(record.image).then(uri => {
                if (!wanted()) { finish(null); return; }
                const image = new Image();
                image.onload = () => finish(() => ({map: imageTexture(record, image), values: null, ramp: null}));
                image.onerror = () => finish(null);
                image.src = uri;
            }, () => finish(null));
            else finish(null);
            return null;
        }
        function releasePicture(index: number) {
            pictureLoads.delete(index);
            const known = pictures.get(index);
            pictures.delete(index);
            if (typeof known !== "object") return;
            for (const texture of [known.map, known.values, known.ramp]) texture?.dispose();
            drapes.release(index);
        }
        // ``seeing``: whether the see-through pass is drawn, which takes the ground over the solids
        // into it. ``density``: device pixels a CSS pixel, which the contours' widths are drawn in.
        function syncGround(seeing: boolean, density: number) {
            if (!groundShown && groundImage >= 0) releasePicture(groundImage);
            const picture = groundShown && groundImage >= 0 ? pictureOf(groundImage) : null, record = groundImage >= 0 ? S.surfaces![groundImage] : null;
            // While the image shown is on its way, or could not be read, no ground is drawn, as on
            // the page.
            const wanted = groundShown && (groundImage < 0 || picture) ? groundShape() : null;
            if (wanted && ground?.shape !== wanted.key) {
                const shape = wanted.make();
                if (!ground) ground = buildGround(shape, wanted.key);
                else {
                    const old = ground.opaque.geometry;
                    for (const mesh of groundMeshes(ground)) mesh.geometry = shape;
                    ground.shape = wanted.key; old.dispose();
                }
            }
            if (!ground) return;
            const on = !!wanted, open = groundAlpha < 1;
            ground.opaque.visible = on && !open;
            ground.depth.visible = ground.see.visible = on && open;
            ground.over.visible = on && !seeing;
            ground.overSee.visible = on && seeing;
            look.map.value = picture?.map ?? null; look.hasMap.value = picture ? 1 : 0;
            if (record) look.box.value = [record.extent[0] - O[0], record.extent[1] - O[1], record.extent[2] - O[0], record.extent[3] - O[1]];
            look.edge.value = picture && record?.image_kind === "surface" ? 1 : 0;
            look.shade.value = shadeDrapes ? 1 : 0;
            const s = picture?.values ? drapes.settings(groundImage, density) : null;
            drape.vdOn.value = s ? 1 : 0;
            if (s && picture) {
                drape.vdValues.value = picture.values; drape.vdRamp.value = picture.ramp;
                drape.vdSize.value = s.size; drape.vdStretch.value = s.stretch; drape.vdLevels.value = s.levels; drape.vdCount.value = s.count;
                drape.vdWidths.value = s.widths; drape.vdColour.value = s.colour; drape.vdHeavier.value = s.heavier; drape.vdHalo.value = s.halo; drape.vdDash.value = s.dash;
            }
            const over = (S.ground_opacity_over_solids ?? 0.4) * groundAlpha;
            for (const mesh of [ground.depth, ground.see]) (mesh.material as Material3).uniforms.alpha.value = groundAlpha;
            for (const mesh of [ground.over, ground.overSee]) (mesh.material as Material3).uniforms.alpha.value = over;
        }

        // ------------------------------------------------------------------ shells and bodies
        // A body's material: matte Lambert under the lights above, its light darkened by the
        // solids' ambient occlusion and written as sRGB by its own shader, then whitened toward
        // its silhouette by its glow (in the scene style's glow colour), striped, and dotted
        // beyond the depth of investigation (the page's STIPPLE_GLSL). A see-through body takes no
        // occlusion and no glow, and writes the see-through pass's colours (SHELL_SEE_OUTPUT). A
        // solid the occlusion is not worked out for (a volume's cells, ``occlusion`` false) takes
        // none. Drawn as instances (a volume's cells), each instance is placed by its own matrix
        // and coloured by its own colour, times ``colour``.
        type Look = {colour: Colour; glow: number[]; stripes: boolean; dotted: boolean; see: boolean; occlusion?: boolean};
        function bodyMaterial(look: Look) {
            const made = new THREE.MeshLambertMaterial({side: THREE.DoubleSide});
            made.color.setRGB(toLinear(look.colour[0]), toLinear(look.colour[1]), toLinear(look.colour[2]));
            const own = {glow: {value: look.glow}, stripes: {value: look.stripes ? 1 : 0}, alpha: {value: 1}, firm: {value: 1}, transparencyPass: look.see ? seePass : {value: 0}};
            made.userData.own = own;
            made.onBeforeCompile = shader => {
                Object.assign(shader.uniforms, {vexag: shared.vexag, up: shared.up, east: shared.east, north: shared.north, stipple: shared.stipple, look: shared.look, lookHaze: shared.lookHaze, lookHorizon: shared.lookHorizon, lookPivot: shared.lookPivot}, occlusion, own);
                shader.vertexShader = shader.vertexShader
                    .replace("#include <common>", "#include <common>\nuniform float vexag;varying vec3 wp;varying vec3 vn;varying vec3 vpos;varying float vd;")
                    .replace("#include <fog_vertex>", "#include <fog_vertex>\n{vec4 placed=vec4(transformed,1.);\n#ifdef USE_INSTANCING\nplaced=instanceMatrix*placed;\n#endif\nplaced=modelMatrix*placed;wp=vec3(placed.xy,placed.z/vexag);}vpos=mvPosition.xyz;vd=length(vpos);vn=transformedNormal;");
                shader.fragmentShader = shader.fragmentShader
                    .replace("#include <common>", `#include <common>
uniform vec3 glow;uniform int stripes;uniform float alpha;uniform float firm;uniform int transparencyPass;uniform vec3 up;
uniform sampler2D occlusion;uniform vec2 occlusionLow;uniform float occlusionNear;uniform float occlusionSpan;uniform float occlusionOn;uniform vec3 occlusionTile;uniform float occlusionShare;
${SceneLook.GLSL}
varying vec3 wp;varying vec3 vn;varying vec3 vpos;varying float vd;
${SceneShading.GLSL}
${look.dotted ? o.stipple.glsl : ""}
${SceneOcclusion.UPSAMPLE}
float occluded(){if(${look.see || look.occlusion === false ? "true" : "occlusionOn<.5"})return 1.;
 float key=log(max(-vpos.z,occlusionNear)/occlusionNear)/occlusionSpan;
 return mix(1.,occlusionAt(occlusion,occlusionLow,key,occlusionSpan,occlusionTile),occlusionShare);}`)
                    .replace("#include <opaque_fragment>", `vec3 rgb=hazed(toSrgb(outgoingLight*occluded()),1./gl_FragCoord.w);float a=${look.see ? "firm>.5?rimAlpha(alpha,vn,-vpos):alpha" : "alpha"};
 if(glow.x>0.){float toward=dot(normalize(vn),normalize(-vpos))*glow.z;rgb=mix(rgb,${GLOW},glow.x*pow(1.-abs(toward),2.));}
 if(stripes==1&&fract((wp.x+wp.y+wp.z)/18.)<0.35)rgb*=0.55;${look.dotted ? "rgb*=mix(1.,.55,stippled(normalize(vn)));" : ""}
 ${SHELL_SEE_OUTPUT}`)
                    .replace("#include <tonemapping_fragment>", "").replace("#include <colorspace_fragment>", "");
            };
            made.customProgramCacheKey = () => `scene-body:${look.dotted ? 1 : 0}:${look.see ? 1 : 0}:${look.occlusion === false ? 0 : 1}`;
            return look.see ? seeThrough(made) : made;
        }
        // A see-through body leaves its mark in the frame's stencil, untested by nothing but the
        // solids' depth, so the ground over it is laid as over a solid.
        const markMaterial = stencil(material(PLAIN_VERTEX, "void main(){gl_FragColor=vec4(0.);}", {}, {colorWrite: false, depthWrite: false}), MARKED, MARKED);
        // The solids drawn again for their depth alone: without the ranks' steps for the
        // occlusion, and with them in the see-through pass, marking the stencil as they mark the
        // frame's (each solid's own copy, ``drawn``); the geological surfaces, which take no
        // steps, likewise.
        const depthOnly = material(PLAIN_VERTEX, "void main(){gl_FragColor=vec4(0.);}", {}, {colorWrite: false});
        const depthMarked = stencil(material(PLAIN_VERTEX, "void main(){gl_FragColor=vec4(0.);}", {}, {colorWrite: false}), MARKED, MARKED);
        // A trench's channel drawn again for its depth alone, as it is drawn: from inside.
        const depthFront = material(PLAIN_VERTEX, "void main(){gl_FragColor=vec4(0.);}", {}, {colorWrite: false, side: THREE.FrontSide});
        // A surface drawn three ways, one shown at a time: solid, see-through, and its mark.
        type Drawn = {mesh: Mesh3; see: Mesh3; mark: Mesh3};
        // ``faces`` are the whole drawn surface's triangles, as its record holds them, whatever the
        // small-pieces switch leaves drawn: a piece of it is a run of them (solid_pieces).
        type Built = {body: Drawn; beyond: Drawn | null; halos: Mesh3[]; faces: ArrayLike<number>; edges: Lines3 | null | undefined; own: Set<{dispose: () => void}>};
        const bodies = new Map<number, Built | "loading" | "error" | "empty">(), bodyShown = new Set<number>(), beyondShown = new Set<number>(), edgesShown = new Set<number>();
        const bodyAlpha = new Map<number, number>(), bodyFaint = new Set<number>();
        // A body's fill where the page has changed it from the one its record gives (a deposit
        // body while the reader colours the bodies by deposit model).
        const bodyColour = new Map<number, Colour>();
        // The record each shell was installed from, which it is installed from again when the
        // page's small-pieces switch changes what it draws (reshape), without loading its file
        // again.
        const records = new Map<number, SceneBody & SceneMeshRecord>();
        // A glowing body's halo: the body pushed out by the halo's pixels, its faces turned to the
        // eye only, in the glow's colour at up to the halo's alpha of its glow, soft at its outer
        // edge (the page's HALO_FADE_GLSL).
        const HALO_FRAGMENT = `uniform vec3 glow;uniform float alpha;varying vec3 vn;varying vec3 vpos;${o.halo.glsl}
void main(){float toward=dot(normalize(vn),normalize(-vpos))*glow.z;if(toward<=0.)discard;gl_FragColor=vec4(${GLOW},clamp(alpha*glow.x*haloFade(toward),0.,1.));}`;
        function surface(r: SceneMeshRecord, cell: number | undefined) {
            const v = o.vertices(r), all = o.faces(r), drawn = o.drawnFaces(v, all, cell);
            if (!drawn.length) return null;
            return {v, all, shape: geometry(local(v), SceneShading.smoothNormals(v, all), drawn)};
        }
        // A body drawn on its cells' faces as the reader's Bodies switch asks (SceneLook.cellBody).
        function cellSurface(mask: NonNullable<SceneBody["cell_mask"]>, variant: Exclude<typeof appearance.bodies, "contour">, cell: number | undefined) {
            const made = SceneLook.cellBody(mask, variant), drawn = o.drawnFaces(made.positions, made.faces, cell);
            if (!drawn.length) return null;
            return {v: made.positions, all: made.faces, shape: geometry(local(made.positions), made.normals, drawn)};
        }
        // A surface solid, see-through and as its mark, in the colours and dots of ``look``, a
        // number of ``steps`` behind the others; the solid is drawn again for the solids' depth,
        // without the steps for the occlusion and with them for the see-through pass (its child,
        // so shown and hidden with it). The see-through pass needs the steps: where a shell's face
        // lies on the ground, as an inversion's shell cut at the terrain does, the steps leave the
        // ground in front, and without them the ground over the solids fought the face.
        function drawn(key: string, shape: Mesh3["geometry"], look: Omit<Look, "see">, steps: number, solidStencil: [number, number], own: Built["own"]): Drawn {
            const solid = behind(stencil(bodyMaterial({...look, see: false}), solidStencil[0], solidStencil[1]), steps);
            const clear = behind(stencil(bodyMaterial({...look, glow: [0, 0, 1], see: true}), MARKED, MARKED), steps);
            const made = {mesh: keyed(new THREE.Mesh(shape, solid), key, ORDER.solid, LAYER.first, LAYER.solids),
                see: keyed(new THREE.Mesh(shape, clear), key, ORDER.solid, LAYER.see),
                mark: keyed(new THREE.Mesh(shape, behind(markMaterial.clone(), steps)), "", ORDER.mark)};
            const depth = behind(depthMarked.clone(), steps), ranked = new THREE.Mesh(shape, depth);
            ranked.layers.set(LAYER.ranked); made.mesh.add(ranked);
            for (const item of [solid, clear, depth, made.mark.material as Material3]) own.add(item);
            own.add(shape);
            return made;
        }
        function installBody(i: number, r: SceneBody & SceneMeshRecord) {
            records.set(i, r);
            const bd = S.bodies[i], cell = bd.display_cell_m ?? undefined, source = r.doi_solid ?? r;
            const made = bd.cell_mask && appearance.bodies !== "contour" ? cellSurface(bd.cell_mask, appearance.bodies, cell) : surface(source, cell);
            // The shell's box is its whole surface's, whatever of
            // it the solid within the depth of investigation and the small-pieces switch leave
            // drawn: the details, the legend's list of what is on the screen and a row's zoom
            // read it.
            const box = SceneInspection.vertexBounds(o.vertices(r));
            if (!made) { bodies.set(i, "empty"); o.installed(i, box, source); return; }
            const glow = o.glow(i), out = bd.deposit ? SceneShading.outwardSign(made.v, made.all) : 1, own: Built["own"] = new Set();
            const body = drawn(`body:${i}`, made.shape, {colour: bodyColour.get(i) ?? bd.colour, glow: [glow, 0, out], stripes: bd.pattern === "stripes", dotted: false},
                o.rank.body(i), glow > 0 ? [MARKED | GLOWING, MARKED | GLOWING] : [MARKED, MARKED | GLOWING], own);
            const halos: Mesh3[] = [];
            if (glow > 0) {
                const halo = (alpha: number) => ({glow: {value: [glow, 1, out]}, inflate: {value: o.halo.px * out}, alpha: {value: alpha}});
                const mask = stencil(material(INFLATED_VERTEX, HALO_FRAGMENT, halo(1), {colorWrite: false, depthWrite: false}), HALO, HALO);
                const lit = stencil(material(INFLATED_VERTEX, HALO_FRAGMENT, halo(o.halo.alpha), {depthTest: false, depthWrite: false, transparent: true, blending: THREE.AdditiveBlending}),
                    HALO, 0, THREE.EqualStencilFunc, HALO | GLOWING);
                halos.push(keyed(new THREE.Mesh(made.shape, mask), "", ORDER.haloMask), keyed(new THREE.Mesh(made.shape, lit), "", ORDER.haloGlow, LAYER.last));
                own.add(mask); own.add(lit);
            }
            // A shell's part beyond its depth of investigation: its shell's colour, dotted, behind
            // every body (two ground ranks less its shell's rank) so a solid wins where they meet.
            const part = r.beyond_doi ? surface(r.beyond_doi, cell) : null;
            const beyond = part ? drawn(`beyond:${i}`, part.shape, {colour: bd.colour, glow: [0, 0, 1], stripes: false, dotted: true}, o.rank.beyond(i), [MARKED, MARKED | GLOWING], own) : null;
            bodies.set(i, {body, beyond, halos, faces: made.all, edges: undefined, own});
            o.installed(i, box, source);
        }
        // A solid's feature outlines (SceneShading.featureEdges), worked out the first time they
        // are shown, from the triangles drawn, so a small piece
        // left out has none.
        function buildEdges(built: Built) {
            const shape = built.body.mesh.geometry, positions = shape.attributes.position.array, index = shape.index!.array;
            const lines = SceneShading.featureEdges(positions, index), stride = SceneShading.OUTLINE_STRIDE, count = lines.length / stride;
            const columns = [3, 3, 3, 1].map(size => new Float32Array(count * size)), offsets = [0, 3, 6, 9];
            for (let k = 0; k < count; k++) columns.forEach((column, c) => { const size = column.length / count; for (let j = 0; j < size; j++) column[k * size + j] = lines[k * stride + offsets[c] + j]; });
            const made = new THREE.BufferGeometry();
            ["position", "na", "nb", "always"].forEach((name, c) => made.setAttribute(name, new THREE.BufferAttribute(columns[c], c === 3 ? 1 : 3)));
            made.computeBoundingSphere();
            const look = stencil(material(EDGE_VERTEX, "uniform vec3 colour;varying float keep;void main(){if(keep<.5)discard;gl_FragColor=vec4(colour,1.);}",
                {colour: {value: SceneShading.OUTLINE_COLOUR}}, {depthWrite: false}), MARKED, MARKED);
            const edges = keyed(new THREE.LineSegments(made, look), "", ORDER.edges);
            edges.frustumCulled = false;
            built.own.add(made); built.own.add(look);
            return edges;
        }
        // Whether a see-through body is shown this frame.
        let seeing = false;
        function syncBodies() {
            seeing = false;
            S.bodies.forEach((bd, i) => {
                const on = bodyShown.has(i);
                if (on && !bodies.has(i)) {
                    const source = readable(bd);
                    if (source instanceof Promise) {
                        bodies.set(i, "loading"); loading++;
                        source.then(r => installBody(i, r as SceneBody & SceneMeshRecord))
                            .catch(() => bodies.set(i, "error")).finally(() => { loading--; o.changed(); });
                    } else if (source) installBody(i, source as SceneBody & SceneMeshRecord);
                }
                const built = bodies.get(i);
                if (typeof built !== "object") return;
                const alpha = bodyAlpha.get(i) ?? 1, solid = alpha >= 1;
                const place = (made: Drawn | null, shown: boolean) => {
                    if (!made) return;
                    made.mesh.visible = shown && solid; made.see.visible = made.mark.visible = shown && !solid;
                    const own = (made.see.material as Lambert3).userData.own as {alpha: Uniform; firm: Uniform};
                    own.alpha.value = alpha; own.firm.value = bodyFaint.has(i) ? 0 : 1;
                    if (shown && !solid) seeing = true;
                };
                place(built.body, on); place(built.beyond, on && beyondShown.has(i));
                for (const halo of built.halos) halo.visible = on && solid;
                if (on && edgesShown.has(i) && built.edges === undefined) built.edges = buildEdges(built);
                if (built.edges) built.edges.visible = on && edgesShown.has(i);
            });
        }
        // A shell whose drawn triangles the page changed (the small-pieces switch) is installed
        // again from its record; one not yet installed takes the switch as it is when it is.
        function reshape(key: string) {
            const match = /^body:(\d+)$/.exec(key), i = match ? +match[1] : -1, record = records.get(i);
            if (!record) return;
            const built = bodies.get(i);
            if (typeof built === "object") {
                for (const made of [built.body, built.beyond]) if (made) for (const mesh of [made.mesh, made.see, made.mark]) root.remove(mesh);
                for (const mesh of [...built.halos, ...(built.edges ? [built.edges] : [])]) root.remove(mesh);
                for (const item of built.own) { if (item instanceof THREE.MeshLambertMaterial || item instanceof THREE.ShaderMaterial) seeMaterials.delete(item); item.dispose(); }
            }
            bodies.delete(i);
            installBody(i, record);
            if (outlined && new RegExp(`^(body|beyond|piece):${i}(:|$)`).test(outlined)) { const open = outlined; outline(null); outline(open); }
        }

        // ------------------------------------------------------------------ lines (SceneLines)
        // Every line the view draws is a set of SceneLines: its casing, its core and, where asked,
        // its hidden stretches dashed, one mesh each over one geometry, drawn in that order.
        type LineSet = {meshes: Mesh3[]; shape: Mesh3["geometry"]; own: Material3[]};
        const scenePoint = (p: ArrayLike<number>) => [p[0] - O[0], p[1] - O[1], p[2] - O[2]];
        const lineMaterial = (vertex: string, fragment: string, own: Record<string, Uniform>, settings: Record<string, unknown>) => material(vertex, fragment, own, settings as Partial<Material3>);
        // A set of lines along ``paths`` (absolute coordinates, true metres) with ``marks`` on them,
        // drawn as ``look`` asks at ``order`` in the last rendering, opening the details of ``key``;
        // ``settings`` overrides its materials' (a hole's stretch inside a body is drawn untested
        // for depth), and ``clipped`` false leaves it whole where the slice cuts.
        function lineSet(paths: ArrayLike<number>[][], look: Parameters<typeof SceneLines.materials>[0], key: string, order: number, marks: Parameters<typeof SceneLines.geometry>[1] = [], clipped = true, settings: Partial<Material3> = {}): LineSet | null {
            const shape = SceneLines.geometry(paths.map(path => path.map(scenePoint)), (marks || []).map(m => ({...m, at: scenePoint(m.at), toward: scenePoint(m.toward)})));
            if (!shape.index?.count) { shape.dispose(); return null; }
            const own = SceneLines.materials(look, (vertex, fragment, uniforms, made) => lineMaterial(vertex, fragment, uniforms, {...made, ...settings, ...(clipped ? {} : {clipping: false})}));
            const meshes = own.map((made, k) => {
                const mesh = keyed(new THREE.Mesh(shape, made), key, order + k * 0.001, LAYER.last);
                mesh.frustumCulled = false; mesh.userData.hiddenPass = made.uniforms.linePass.value === 2;
                return mesh;
            });
            return {meshes, shape, own};
        }
        function dropLines(set: LineSet | null) {
            if (!set) return;
            for (const mesh of set.meshes) root.remove(mesh);
            set.shape.dispose();
            for (const made of set.own) made.dispose();
        }
        // A set of lines drawn at another weight (an IP line's curtain while its line is under
        // the pointer).
        const weigh = (set: LineSet, weight: {width: number; casing: number}) => {
            for (const made of set.own) (made.uniforms.lineSize as Uniform).value = [weight.width / 2, weight.casing];
        };
        const showLines = (set: LineSet | null, on: boolean) => { if (set) for (const mesh of set.meshes) mesh.visible = on && (!mesh.userData.hiddenPass || appearance.hiddenLines); };
        // A line on the ground lies on the ground's own triangles (the page's drape), LINE_LIFT_M
        // above them, as the frame's lines and labels stand on the ground the page draws.
        const LINE_LIFT_M = 0.5;
        const draped = (points: number[][], lift = LINE_LIFT_M) => o.drape(points, lift);

        // ------------------------------------------------------------------ drill holes
        const ds = o.drillStyle;
        const TRACK_VERTEX = `uniform float vexag;${SceneDrillLogs.GLSL}void main(){vec4 world=modelMatrix*vec4(position,1.);vec3 q=drillPlace(world.xyz,normal,uv,vexag);gl_Position=projectionMatrix*viewMatrix*vec4(q,1.);}`;
        // A core pXRF track, flat in its class's colour beside the trace, hatched where only an
        // unconverted instrument read it; a point log's marker lit plainly (SceneShading.PLAIN_GLSL).
        const TRACK_FRAGMENT = "uniform vec3 colour;uniform vec3 hatchColour;uniform int hatch;varying float vh;void main(){gl_FragColor=vec4(hatch==1&&fract(vh*1.5)<0.45?hatchColour:colour,1.);}";
        const POINT_VERTEX = "varying vec3 vn;void main(){vn=normalMatrix*normal;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}";
        const POINT_FRAGMENT = `uniform vec3 colour;varying vec3 vn;${SceneShading.PLAIN_GLSL}void main(){gl_FragColor=vec4(colour*plainLight(vn),1.);}`;
        // A hole's trace, a log's sleeve along it and each sleeve over a proposed hole's target is
        // drawn two ways at once: a line of one width on the screen (SceneLines), ``minimumPx``
        // wide with its casing, and a tube of its true radius, lit from the eye as a round tube
        // reads (its whole colour along its middle, the one place a reader takes its colour from,
        // so it matches the legend, darkening to TUBE_AMBIENT of it at its sides), drawn only
        // where it is wider on the screen than the line. Far off, and along a long
        // trace, the line shows; close up the tube covers it. With the reader's Lit tubes off
        // (``tubes``) the line alone is drawn at every distance. A proposed hole's line and
        // sleeves are cased ``casingPx`` wide on each side in the trace's dark rim colour; every
        // other line carries a rim of RIM_PX in that colour inside its least width, as its tube's
        // darkened edge did before.
        const TUBE_AMBIENT = 0.55, RIM_PX = 0.75;
        const TUBE_VERTEX = `uniform float vexag;uniform float pxm;uniform float tubeRadius;varying vec3 tubeNormal;varying float tubePx;
void main(){vec4 world=modelMatrix*vec4(position,1.);vec4 seen=viewMatrix*world;tubeNormal=mat3(viewMatrix)*normalize(vec3(normal.xy,normal.z/vexag));tubePx=tubeRadius/max(length(seen.xyz)*pxm,1e-9);gl_Position=projectionMatrix*seen;}`;
        const TUBE_FRAGMENT = `uniform vec3 colour;uniform float tubeLeast;varying vec3 tubeNormal;varying float tubePx;
void main(){if(tubePx<tubeLeast)discard;float facing=abs(normalize(tubeNormal).z);gl_FragColor=vec4(colour*(${TUBE_AMBIENT.toFixed(2)}+${(1 - TUBE_AMBIENT).toFixed(2)}*facing),1.);}`;
        /** A drill symbol drawn: its meshes, in the order drawn, and how to let them go. Each
            mesh is ordered as a hole's (ORDER.holes, its line's casing and hidden parts a step
            after), so a layer drawn elsewhere moves every one of them by the same step. */
        type DrillDrawn = {meshes: Mesh3[]; tubes: Mesh3[]; colour: Colour; radius: number; casing: number; drop: () => void};
        function drillLine(paths: Vec3[][], colour: Colour, radius: number, minimumPx: number, casingPx: number, settings: Partial<Material3>, mark: (made: Material3) => void): DrillDrawn {
            const weight = casingPx > 0 ? {width: minimumPx, casing: casingPx} : {width: Math.max(1, minimumPx - 2 * RIM_PX), casing: RIM_PX};
            const line = lineSet(paths.map(path => path.map(p => [p[0], p[1], p[2]])), {colour, weight, casing: ds.trace_halo_color, pull: 0}, "", ORDER.holes, [], true, settings);
            for (const made of line?.own ?? []) mark(made);
            const made = SceneDrillLogs.tubeGeometry(paths, radius, ds.tube_sides), tubes: Mesh3[] = [];
            if (made.indices.length) {
                const lit = material(TUBE_VERTEX, TUBE_FRAGMENT, {colour: {value: colour}, tubeRadius: {value: radius}, tubeLeast: {value: weight.width / 2 + weight.casing}}, settings);
                mark(lit);
                const tube = new THREE.Mesh(geometry(local(made.positions), made.normals, made.indices), lit);
                tube.frustumCulled = false; tube.userData.tube = true; tube.renderOrder = ORDER.holes;
                tubes.push(tube);
            }
            const meshes = [...(line?.meshes ?? []), ...tubes];
            return {meshes, tubes, colour, radius, casing: casingPx, drop: () => { dropLines(line); for (const tube of tubes) { root.remove(tube); tube.geometry.dispose(); (tube.material as Material3).dispose(); } }};
        }
        // A drill symbol as the page's builders describe it (DrillMesh): a trace or a log's
        // sleeve along its paths, a track's ribbon, or a point log's marker; null where it has no
        // triangle.
        function drillSymbol(m: DrillMesh, settings: Partial<Material3> = {}, mark: (made: Material3) => void = () => {}): DrillDrawn | null {
            if (m.paths) {
                const drawn = drillLine(m.paths, m.colour, m.radius ?? ds.radius_m, m.minimum_px ?? ds.trace_minimum_px, 0, settings, mark);
                return drawn.meshes.length ? drawn : null;
            }
            const colour = {value: m.colour};
            let made: MeshGeometry | null = null, look: Material3 | null = null;
            if (m.shape) {
                made = m.shape;
                look = material(TRACK_VERTEX, TRACK_FRAGMENT, {colour, hatchColour: {value: ds.hatch_color}, hatch: {value: m.hatch ? 1 : 0}, drill: {value: 2},
                    drillSize: {value: [ds.radius_m, ds.trace_minimum_px, ds.track_width_m, ds.track_minimum_px]}}, settings);
            } else if (m.point) {
                made = SceneDrillLogs.pointGeometry(m.point, ds.point_radius_m, ds.sphere_theta_resolution, ds.sphere_phi_resolution);
                look = material(POINT_VERTEX, POINT_FRAGMENT, {colour}, settings);
            }
            if (!made?.indices.length || !look) { look?.dispose(); return null; }
            mark(look);
            const mesh = new THREE.Mesh(geometry(local(made.positions), made.normals, made.indices, made.uvs ?? null), look);
            mesh.frustumCulled = false; mesh.renderOrder = ORDER.holes;
            return {meshes: [mesh], tubes: [], colour: m.colour, radius: 0, casing: 0, drop: () => { root.remove(mesh); mesh.geometry.dispose(); look!.dispose(); }};
        }
        // Every proposed hole is drawn in the colour its drill package draws it in, whatever its
        // class (SceneInspection.proposedColour), as a continuous line along its planned path,
        // wider where it is the best-ranked hole of its drill calculation, with a sleeve wider
        // still over its predicted target interval (a deposit-body hole's over its stretch
        // through its body); the class is named in words, in the layer tree, the legend and the
        // details. Its line and sleeves are cased, drawn over a dark rim proposed_casing_px wider
        // on each side, as its drill package strokes them in black: the package colours lie near
        // the palettes the view draws data in (gold 1.7 CIEDE2000 from plasma), and of the two
        // tones one lies 15 or more from every colour the hole can cross, the drawing standard's
        // two-tone rule. A drilled hole is drawn in its campaign's colour: a historical
        // hole in historical_color, a hole of the current drilling in actual_color. Each is drawn
        // after the see-through bodies, over them, and before the ground, which leaves its pixels
        // to it. A trace is picked by its distance on the screen from the traced path and its
        // drawn half-width.
        const holeMark = (made: Material3) => { stencil(made, HOLE, HOLE); };
        const holeParts = new Map<number, {pieces: DrillDrawn[]; path: Vec3[]; half: (metre: number) => number}>(), holeShown = new Set<number>();
        o.holes.forEach((hole, i) => {
            if (!hole.path) return;
            const p = hole.h.proposal, proposed = hole.kind === "proposed", pieces: DrillDrawn[] = [];
            const colour = proposed ? SceneInspection.proposedColour(p, ds.planned_color) : hole.kind === "historical" ? ds.historical_color : ds.actual_color;
            const radius = proposed && p?.best ? ds.proposed_best_radius_m : ds.radius_m, minimum = ds.trace_minimum_px + (radius > ds.radius_m ? 2 : 0);
            const casing = proposed ? ds.proposed_casing_px : 0;
            pieces.push(drillLine([hole.path], colour, radius, minimum, casing, {}, holeMark));
            if (proposed) for (const zone of p?.intervals || []) {
                if (zone.kind !== "target zone" && zone.kind !== "deposit body") continue;
                const piece = SceneDrillLogs.along(hole.path, zone.from_m, zone.to_m);
                if (piece) pieces.push(drillLine([piece], colour, ds.proposed_target_radius_m, ds.trace_minimum_px + 4, casing, {}, holeMark));
            }
            for (const piece of pieces) for (const mesh of piece.meshes) keyed(mesh, `hole:${i}`, mesh.renderOrder || ORDER.holes, LAYER.last);
            holeParts.set(i, {pieces, path: hole.path, half: metre => Math.max(radius / Math.max(metre, 1e-9), minimum / 2) + casing});
        });

        // ------------------------------------------------------------------ drill logs
        // The drill logs, core pXRF tracks and point logs the page holds (SceneDrillLogs), drawn
        // as its holes are and after their traces, so a log's sleeve covers the trace it lies on;
        // each built the first time it is drawn and let go once the page no longer holds it
        // (another channel or other elements chosen, or the holes of an area switched off).
        const LOG_ORDER = ORDER.holes + 0.5;
        const logMeshes = new Map<DrillMesh, DrillDrawn | null>();
        let logsShown = true;
        function syncLogs() {
            const held = new Set(o.logs().meshes.filter((m): m is DrillMesh => !!m));
            logMeshes.forEach((drawn, m) => {
                if (held.has(m)) return;
                drawn?.drop();
                logMeshes.delete(m);
            });
            if (logsShown) for (const m of held) if (!logMeshes.has(m)) {
                const drawn = drillSymbol(m, {}, holeMark);
                for (const mesh of drawn?.meshes ?? []) keyed(mesh, "", LOG_ORDER + (mesh.renderOrder - ORDER.holes), LAYER.last);
                logMeshes.set(m, drawn);
            }
            logMeshes.forEach(drawn => { for (const mesh of drawn?.meshes ?? []) mesh.visible = logsShown && (!mesh.userData.tube || appearance.tubes); });
        }
        // A hole's stretch inside a deposit body shown is drawn through the body's surface, since
        // the body is opaque and the stretch lies inside it: untested for depth, only where a solid
        // or a hole is drawn (MARKED or HOLE), so it shows where its body shows (through the
        // see-through ground as the body does) and not where the opaque ground covers it. It is
        // drawn after everything but the mark round the open feature, and its dark rim sets it apart from its body's glow.
        const CROSSING_ORDER = ORDER.haloSee + 0.5;
        const crossingMeshes = new Map<number, DrillDrawn | null>(), crossingShown = new Set<number>();
        function syncCrossings() {
            o.crossings.forEach((m, k) => {
                const on = crossingShown.has(k);
                if (on && !crossingMeshes.has(k)) {
                    const drawn = m ? drillSymbol(m, {depthTest: false, depthWrite: false, transparent: true}, made => { stencil(made, 0, 0, THREE.NotEqualStencilFunc, MARKED | HOLE); }) : null;
                    for (const mesh of drawn?.meshes ?? []) keyed(mesh, "", CROSSING_ORDER + (mesh.renderOrder - ORDER.holes), LAYER.last);
                    crossingMeshes.set(k, drawn);
                }
                for (const mesh of crossingMeshes.get(k)?.meshes ?? []) mesh.visible = on && (!mesh.userData.tube || appearance.tubes);
            });
        }

        // ------------------------------------------------------------------ sections, sample markers and trenches
        // A textured layer carries its colours in its image (the page's TexturedMesh): a section
        // hung below its line, a layer of sample markers indexing a colour strip, or a trench's
        // channel. Its image is read only while the layer is shown, and a
        // section's own stretch in place of its shells' fixed scale while the reader asks for it.
        const TX = o.textured;
        // A sample marker grows far off about its ground point (the page's MARKER_GLSL, its
        // normals its vertices' offsets from its centre); every other textured layer has marker.x
        // 0 and stays where it is.
        const TEXTURED_VERTEX = `uniform float vexag;uniform vec3 eye;uniform float pxm;varying vec2 vuv;varying vec3 vn;${TX.markerGlsl}
void main(){vec4 world=modelMatrix*vec4(position,1.);vec3 q=markerPlace(world.xyz,normal,vexag);vuv=uv;vn=normalMatrix*normal;gl_Position=projectionMatrix*viewMatrix*vec4(q,1.);}`;
        // The image's colours are stored times their opacity, so a clear pixel adds no colour to
        // those filtered with it, and the opacity is divided out again. A proposed trench is lit
        // plainly (SceneShading.PLAIN_GLSL), so its walls and floor read apart.
        const TEXTURED_FRAGMENT = `uniform sampler2D map;uniform float alpha;uniform int lit;uniform int transparencyPass;varying vec2 vuv;varying vec3 vn;${SceneShading.PLAIN_GLSL}${SceneLook.GLSL}
void main(){vec4 c=texture2D(map,vuv);if(c.a>0.)c.rgb/=c.a;float a=clamp(alpha*c.a,0.,1.);if(a<=0.)discard;vec3 rgb=c.rgb;
 if(lit==1)rgb*=plainLight(vn);${SEE_OUTPUT}}`;
        // A trench's channel is opaque and drawn from inside alone, its faces wound to face into
        // the channel: seen through the see-through ground its near wall would otherwise cover the
        // cut it bounds. It marks nothing, since the ground is cut open over it, and is drawn after
        // the halos' marks, so only a solid hides a halo.
        const TRENCH_ORDER = ORDER.haloMask + 0.5;
        type Textured = {meshes: Mesh3[]; shape: Mesh3["geometry"]; own: {map: Uniform}; texture: InstanceType<typeof THREE.Texture> | null; kind: string; wanted: string | null; failed: string | null; trench: boolean; marker: number; frame: LineSet | null};
        const texturedLayers = new Map<number, Textured | "loading" | "error">(), texturedShown = new Set<number>();
        // An IP section's frame: its top along the ground, its foot as deep as it is hung and
        // both its ends, ticked every ``tick_m`` metres down each end (ticks DEPTH_TICK_PX long
        // across the end), light with a dark casing; heavier while its line is under the pointer.
        const CURTAIN_FRAME = {width: 1, casing: 0.75}, CURTAIN_FRAME_LIT = {width: 2.5, casing: 1}, CURTAIN_COLOUR: Colour = [0.9, 0.92, 0.94], DEPTH_TICK_PX = 8;
        function curtainFrame(frame: NonNullable<SceneTextured["frame"]>) {
            const top = frame.top, foot = top.map(p => [p[0], p[1], p[2] - frame.depth_m]);
            if (top.length < 2) return null;
            const ends = [[top[0], foot[0]], [top[top.length - 1], foot[foot.length - 1]]];
            const marks: NonNullable<Parameters<typeof SceneLines.geometry>[1]> = [];
            for (const [high] of ends) for (let d = frame.tick_m; d < frame.depth_m - 1e-6; d += frame.tick_m)
                marks.push({at: [high[0], high[1], high[2] - d], toward: [high[0], high[1], high[2] - d - 1], kind: "tick", length: DEPTH_TICK_PX});
            return lineSet([top, foot, ...ends], {colour: CURTAIN_COLOUR, weight: CURTAIN_FRAME, pull: 1}, "", ORDER.lines, marks);
        }
        function installTextured(i: number, record: SceneTextured & SceneMeshRecord) {
            const v = o.vertices(record), marker = (record.marker_radius_m ?? 0) > 0 ? record.marker_radius_m! : 0, trench = !!record.trench, proposed = !!record.trench?.proposed;
            const shape = geometry(local(v), marker ? TX.markerOffsets(v) : null, o.faces(record), TX.uvs(record));
            if (proposed) shape.computeVertexNormals();
            const own = {map: {value: null as unknown}, alpha: {value: record.alpha ?? 1}, lit: {value: proposed ? 1 : 0}, marker: {value: [marker, TX.markerPx]}};
            const meshes = trench
                ? [keyed(new THREE.Mesh(shape, material(TEXTURED_VERTEX, TEXTURED_FRAGMENT, {...own, transparencyPass: {value: 0}}, {side: THREE.FrontSide})), `trench:${i}`, TRENCH_ORDER, LAYER.first, LAYER.front)]
                // A section or a sample marker is laid over what lies behind it in the see-through
                // pass, and marks its pixels for the ground over the solids:
                // in that pass, and in the frame, which the opaque ground then leaves to it.
                : [keyed(new THREE.Mesh(shape, seeThrough(stencil(material(TEXTURED_VERTEX, TEXTURED_FRAGMENT, {...own, transparencyPass: seePass}), MARKED, MARKED))), `textured:${i}`, ORDER.solid, LAYER.see),
                    keyed(new THREE.Mesh(shape, stencil(material(TEXTURED_VERTEX, TEXTURED_FRAGMENT, {...own, transparencyPass: {value: 0}}, {colorWrite: false, depthWrite: false}), MARKED, MARKED)), "", ORDER.mark)];
            // A marker grows on the screen beyond the box its vertices give.
            for (const mesh of meshes) mesh.frustumCulled = !marker;
            texturedLayers.set(i, {meshes, shape, own, texture: null, kind: "", wanted: null, failed: null, trench, marker, frame: record.frame ? curtainFrame(record.frame) : null});
        }
        // A section's picture is filtered as a ground image is (imageTexture): close up as its
        // record says, far off between mipmap levels each the average of the level above (a class
        // picture by its nearest pixel throughout, so its classes never blend), so a licence-wide
        // view does not pick one cell in many for each screen pixel, which draws the sections as
        // flickering stripes. A colour strip the sample markers or a trench's zones index, one
        // pixel high, is read pixel by pixel alone.
        function texturedTexture(record: SceneTextured, image: HTMLImageElement) {
            const texture = new THREE.Texture(image), nearest = record.interpolation === "nearest", strip = image.naturalHeight <= 1, classes = !!record.legend?.classes;
            texture.flipY = false; texture.premultiplyAlpha = true;
            texture.magFilter = nearest ? THREE.NearestFilter : THREE.LinearFilter;
            texture.minFilter = strip ? texture.magFilter : classes ? THREE.NearestFilter : THREE.LinearMipmapLinearFilter;
            texture.generateMipmaps = !strip && !classes;
            texture.anisotropy = strip || classes ? 1 : anisotropy;
            return uploadedOnce(texture, image);
        }
        // The image a layer shown draws, read the first time it is wanted; the one it drew stays
        // until the next has arrived. One that could not be read is not read again until the
        // layer has been switched off and on; one no longer wanted when its file arrives (the
        // layer switched off meanwhile) is not decoded.
        function texturedImage(i: number, built: Textured) {
            const record = S.textured![i], kind = TX.stretched() && record.stretch_image ? "stretch" : "image";
            if (built.texture && built.kind === kind) { built.wanted = null; return; }
            if (built.wanted === kind || built.failed === kind) return;
            built.wanted = kind; loading++;
            const failed = () => { if (built.wanted === kind) { built.wanted = null; built.failed = kind; } };
            const finish = () => { loading--; o.changed(); };
            SceneAssets.load<string>(kind === "stretch" ? record.stretch_image! : record.image).then(uri => {
                if (built.wanted !== kind) { finish(); return; }
                const image = new Image();
                image.onload = () => {
                    if (built.wanted === kind) {
                        built.wanted = null; built.texture?.dispose();
                        built.texture = texturedTexture(record, image); built.kind = kind; built.own.map.value = built.texture;
                    }
                    finish();
                };
                image.onerror = () => { failed(); finish(); };
                image.src = uri;
            }).catch(() => { failed(); finish(); });
        }
        // Whether a section or a sample marker is drawn this frame, which takes the see-through pass.
        let texturedSeeing = false;
        function syncTextured() {
            texturedSeeing = false;
            (S.textured || []).forEach((record, i) => {
                const on = texturedShown.has(i);
                if (on && !texturedLayers.has(i)) {
                    const source = readable(record);
                    if (source instanceof Promise) {
                        texturedLayers.set(i, "loading"); loading++;
                        source.then(r => installTextured(i, r as SceneTextured & SceneMeshRecord))
                            .catch(() => texturedLayers.set(i, "error")).finally(() => { loading--; o.changed(); });
                    } else if (source) installTextured(i, source as SceneTextured & SceneMeshRecord);
                }
                const built = texturedLayers.get(i);
                if (typeof built !== "object") return;
                // A layer switched off lets its image go and keeps its geometry.
                if (on) texturedImage(i, built);
                else { built.wanted = built.failed = null; if (built.texture) { built.texture.dispose(); built.texture = null; built.own.map.value = null; } }
                const drawn = on && !!built.texture;
                // A trench left uncut (``cut`` false) is outlined on the ground by its lines alone.
                for (const mesh of built.meshes) mesh.visible = drawn && record.trench?.cut !== false;
                showLines(built.frame, drawn);
                if (built.frame) weigh(built.frame, record.line_id !== undefined && record.line_id === highlightedLine ? CURTAIN_FRAME_LIT : CURTAIN_FRAME);
                if (drawn && !built.trench) texturedSeeing = true;
            });
        }
        // The cut in the ground and the lines of the trenches shown whose geometry is read
        // (ThreeEngineOptions.trenches), made again when they change. A trench switched on
        // again cuts the ground and shows its lines at once, while its picture, let go when it
        // was switched off, is read again. Its rims, its line and the stretches where it opens a
        // deposit body are lines on the ground (SceneLines), so far off even a trench a few
        // metres across shows; a stretch over a body is drawn under the trench's line: before
        // it, and pulled toward the eye by SLEEVE_PULL of its half width, less than the line's
        // PULL of its own, so the line lies nearer the eye and over it.
        const SLEEVE_PULL = 2;
        let cutKey = "", rims: LineSet[] = [];
        const trenchShown = (built: Textured | "loading" | "error" | undefined, i: number): built is Textured => typeof built === "object" && built.trench && texturedShown.has(i);
        function syncCut() {
            const drawn: number[] = [];
            texturedLayers.forEach((built, i) => { if (trenchShown(built, i)) drawn.push(i); });
            const key = drawn.sort((a, b) => a - b).join(",");
            if (key === cutKey) return;
            cutKey = key;
            for (const rim of rims) dropLines(rim);
            const made = T.cut(drawn, renderer.capabilities.maxTextureSize), t = made.textures;
            rims = made.lines.map(r => lineSet(r.paths, {colour: r.colour, weight: SceneLines.WEIGHTS[r.weight], dashed: !!r.dashed, ...(r.far ? {far: r.far} : {}), ...(r.weight === "sleeve" ? {pull: SLEEVE_PULL} : {})}, r.key ?? "", ORDER.lines - (r.weight === "sleeve" ? 0.01 : 0), r.marks)).filter((set): set is LineSet => !!set);
            for (const name of ["cutCells", "cutList", "cutSegs"] as const) cut[name].value.dispose();
            cut.cutCells.value = t ? byteTexture(t.cells) : noCut(); cut.cutList.value = t ? byteTexture(t.list) : noCut(); cut.cutSegs.value = t ? byteTexture(t.segs) : noCut();
            cut.cutGrid.value = made.grid; cut.cutSize.value = made.size; cut.cutRows.value = made.rows;
        }

        // ------------------------------------------------------------------ outlines on the ground
        // Each outline layer is drawn by its classes, one set of lines a class in its colour, at
        // its weight (SceneLines.weightOf), its hidden stretches dashed; the areas' outlines
        // dashed. An IP line also carries a tick at each of its stations and an arrow at its end
        // pointing the way its chainage runs (``stations``). Each ring's path is kept, which
        // picking measures the pointer's distance from, and the ring under the pointer can be
        // drawn again wider (``highlight``).
        type BuiltOverlay = {sets: LineSet[]; weight: ReturnType<typeof SceneLines.weightOf>};
        const overlays = new Map<number, BuiltOverlay | "loading" | "error">(), overlayShown = new Set<number>(), ringPaths = new Map<string, Vec3[]>();
        const overlayRings = new Map<number, OverlayRing[]>();
        const TICK_PX = 7, ARROW_PX = 11;
        function stationMarks(ring: OverlayRing, path: number[][]) {
            const marks: NonNullable<Parameters<typeof SceneLines.geometry>[1]> = [], pts = ring.pts;
            if (!ring.stations || pts.length < 2) return marks;
            for (let i = 0; i < pts.length; i++) {
                const a = pts[Math.max(0, i - 1)], b = pts[Math.min(pts.length - 1, i + 1)], z = o.drape([pts[i]], LINE_LIFT_M)[0][2];
                marks.push({at: [pts[i][0], pts[i][1], z], toward: [pts[i][0] + (b[0] - a[0]), pts[i][1] + (b[1] - a[1]), z], kind: "tick", length: TICK_PX});
            }
            const end = path[path.length - 1], before = pts[pts.length - 2], last = pts[pts.length - 1];
            marks.push({at: end, toward: [end[0] + (last[0] - before[0]), end[1] + (last[1] - before[1]), end[2]], kind: "arrow", length: ARROW_PX});
            return marks;
        }
        function installOverlay(oi: number, rings: OverlayRing[]) {
            const ov = S.overlays![oi], colours = new Map(ov.classes.map(c => [c.key, c.colour] as const)), dashed = ov.line_style === "dashed", weight = SceneLines.weightOf(ov);
            const byClass = new Map<string, {paths: number[][][]; marks: NonNullable<Parameters<typeof SceneLines.geometry>[1]>}>();
            rings.forEach((ring, ri) => {
                if (ring.pts.length < 2) return;
                const path = draped(ring.pts, LINE_LIFT_M * (ring.lift || 1));
                ringPaths.set(`overlay:${oi}:${ri}`, path as Vec3[]);
                const group = byClass.get(ring.cls ?? "") ?? {paths: [], marks: []};
                group.paths.push(path); group.marks.push(...stationMarks(ring, path));
                byClass.set(ring.cls ?? "", group);
            });
            const sets: LineSet[] = [];
            byClass.forEach((group, cls) => {
                const set = lineSet(group.paths, {colour: colours.get(cls) || o.style.outline_fallback, weight, dashed, hidden: true}, `overlay:${oi}`, ORDER.lines, group.marks);
                if (set) sets.push(set);
            });
            overlayRings.set(oi, rings);
            overlays.set(oi, {sets, weight});
        }
        // The outline under the pointer (``overlay:<layer>:<ring>``), drawn again over itself two
        // pixels wider in its colour, and the curtains it names (``highlight``).
        let highlighted: string | null = null, highlightSet: LineSet | null = null, highlightedLine: string | null = null;
        function syncOverlays() {
            (S.overlays || []).forEach((ov, oi) => {
                const on = overlayShown.has(oi);
                if (on && !overlays.has(oi)) {
                    if (Array.isArray(ov.rings)) installOverlay(oi, ov.rings);
                    else {
                        overlays.set(oi, "loading"); loading++;
                        SceneAssets.load<OverlayRing[]>(ov.rings).then(rings => installOverlay(oi, rings)).catch(() => overlays.set(oi, "error")).finally(() => { loading--; o.changed(); });
                    }
                }
                const built = overlays.get(oi);
                if (typeof built === "object") for (const set of built.sets) showLines(set, on);
            });
            const match = highlighted ? /^overlay:(\d+):(\d+)$/.exec(highlighted) : null;
            if (highlightSet) showLines(highlightSet, !!match && overlayShown.has(+match[1]));
        }
        function highlight(key: string | null) {
            if (key === highlighted) return;
            highlighted = key; dropLines(highlightSet); highlightSet = null; highlightedLine = null;
            const match = key ? /^overlay:(\d+):(\d+)$/.exec(key) : null, built = match ? overlays.get(+match[1]) : undefined, path = key ? ringPaths.get(key) : undefined;
            if (!match || typeof built !== "object" || !path) return;
            const ov = S.overlays![+match[1]], ring = overlayRings.get(+match[1])?.[+match[2]], colours = new Map(ov.classes.map(c => [c.key, c.colour] as const));
            if (ring?.stations && ring.label) highlightedLine = ring.label;
            const weight = {width: built.weight.width + 2, casing: built.weight.casing + 0.5};
            highlightSet = lineSet([path], {colour: (ring && colours.get(ring.cls!)) || o.style.outline_fallback, weight}, "", ORDER.lines + 0.5, ring ? stationMarks(ring, path) : []);
        }
        // The licence boundary, a thin black line on the ground.
        const boundary = lineSet((S.boundary || []).map(ring => draped(ring)), {colour: o.style.boundary, weight: SceneLines.WEIGHTS.boundary, hidden: true}, "boundary", ORDER.lines);
        let boundaryShown = true;

        // ------------------------------------------------------------------ geological surfaces
        // A geological model unit's surface (GemPy), drawn solid in its colour and lit as the
        // solids are, by a material of its own: it casts no ambient occlusion and
        // takes none, and has no glow, stripes or dots. A ghost of one, while another layer is
        // isolated, is drawn see-through. Each is read the first time it is shown.
        function surfaceMaterial(colour: Colour, see: boolean) {
            const made = new THREE.MeshLambertMaterial({side: THREE.DoubleSide});
            made.color.setRGB(toLinear(colour[0]), toLinear(colour[1]), toLinear(colour[2]));
            const own = {alpha: {value: 1}, transparencyPass: see ? seePass : {value: 0}};
            made.userData.own = own;
            made.onBeforeCompile = shader => {
                Object.assign(shader.uniforms, {look: shared.look, lookHaze: shared.lookHaze, lookHorizon: shared.lookHorizon, lookPivot: shared.lookPivot}, own);
                shader.fragmentShader = shader.fragmentShader
                    .replace("#include <common>", `#include <common>\nuniform float alpha;uniform int transparencyPass;\n${SceneShading.GLSL}\n${SceneLook.GLSL}`)
                    .replace("#include <opaque_fragment>", `vec3 rgb=toSrgb(outgoingLight);float a=alpha;${SHELL_SEE_OUTPUT}`)
                    .replace("#include <tonemapping_fragment>", "").replace("#include <colorspace_fragment>", "");
            };
            made.customProgramCacheKey = () => `scene-geology:${see ? 1 : 0}`;
            return see ? seeThrough(made) : made;
        }
        const geology = new Map<number, Drawn>(), geologyShown = new Set<number>(), geologyAlpha = new Map<number, number>();
        // The solid is drawn again among the ``walls``, so it hides a see-through body behind it
        // as the solids do.
        function installGeology(i: number) {
            const record = S.geology![i], shape = geometry(local(o.vertices(record)), null, o.faces(record));
            shape.computeVertexNormals();
            geology.set(i, {
                mesh: keyed(new THREE.Mesh(shape, stencil(surfaceMaterial(record.colour, false), MARKED, MARKED)), `geology:${i}`, ORDER.solid, LAYER.first, LAYER.walls),
                see: keyed(new THREE.Mesh(shape, stencil(surfaceMaterial(record.colour, true), MARKED, MARKED)), `geology:${i}`, ORDER.solid, LAYER.see),
                mark: keyed(new THREE.Mesh(shape, markMaterial.clone()), "", ORDER.mark),
            });
        }
        // Whether a geological surface is drawn see-through this frame, which takes the
        // see-through pass.
        let geologySeeing = false;
        function syncGeology() {
            geologySeeing = false;
            (S.geology || []).forEach((_, i) => {
                const on = geologyShown.has(i);
                // A geological surface is always written into the page; it waits for the decoder
                // alone, drawn in the frame after it is ready.
                if (on && !geology.has(i) && decoding) installGeology(i);
                const made = geology.get(i);
                if (!made) return;
                const alpha = geologyAlpha.get(i) ?? 1, solid = alpha >= 1;
                made.mesh.visible = on && solid; made.see.visible = made.mark.visible = on && !solid;
                ((made.see.material as Lambert3).userData.own as {alpha: Uniform}).alpha.value = alpha;
                if (on && !solid) geologySeeing = true;
            });
        }

        // ------------------------------------------------------------------ the view's frame
        // The ground grid with its RL post, the floor with the box's upright edges, the MVI arrows
        // and the parts' depth-to-top droppers, in the page's colours and opacities (scene_page
        // FRAME_LINES), as hairlines (SceneLines.WEIGHTS.frame) after the ground and before the
        // see-through ground. Each is given as pairs of points.
        function frameLines(points: ArrayLike<number>, lines: FrameLines) {
            const pairs: number[][][] = [];
            for (let k = 0; k + 5 < points.length; k += 6) pairs.push([[points[k], points[k + 1], points[k + 2]], [points[k + 3], points[k + 4], points[k + 5]]]);
            return lineSet(pairs, {colour: lines.colour, alpha: lines.alpha, weight: SceneLines.WEIGHTS.frame}, "", ORDER.lines);
        }
        const F = o.lines;
        const framing = {grid: F.grid && frameLines(F.grid.points, F.grid), floor: F.floor && frameLines(F.floor.points, F.floor), arrows: F.arrows && frameLines(F.arrows.points, F.arrows)};
        const framingShown = new Set<string>(), droppersShown = new Set<number>();
        // The droppers shown, made again when they change (a part picked in the table shows its
        // own alone).
        let dropperKey = "", droppers: LineSet | null = null;
        function syncFraming() {
            for (const [name, lines] of Object.entries(framing)) showLines(lines, framingShown.has(name));
            const D = F.droppers, shown = [...droppersShown].sort((a, b) => a - b), key = shown.join(",");
            if (!D || key === dropperKey) return;
            dropperKey = key;
            dropLines(droppers); droppers = null;
            if (!shown.length) return;
            const points: number[] = [];
            for (const i of shown) for (let k = 0; k < 6; k++) points.push(D.points[6 * i + k]);
            droppers = frameLines(points, D);
        }

        // ------------------------------------------------------------------ the sketched holes
        // Where a straight line meets the surface of each shell, deposit body and part beyond the
        // depth of investigation shown, read in true metres through each drawn surface's bounding
        // volume hierarchy (three-mesh-bvh): the hole sketch's preview (SceneSketch). Every
        // crossing of the whole line beyond its start is given, so the sketch can tell from their
        // count whether the start lies inside; crossings within a millimetre of each other, where
        // the line passes through an edge two triangles share, count once. A body shown but not
        // yet installed is installed first, as the next frame would install it.
        const lineCaster = new THREE.Raycaster();
        function cross(start: Vec3, along: Vec3) {
            syncBodies();
            const ray = lineCaster.ray, hits: {key: string; distances: number[]}[] = [], pending: string[] = [];
            ray.origin.set(start[0] - O[0], start[1] - O[1], start[2] - O[2]);
            ray.direction.set(along[0], along[1], along[2]).normalize();
            const meet = (key: string, shape: Mesh3["geometry"]) => {
                if (!shape.boundingBox) shape.computeBoundingBox();
                if (!ray.intersectsBox(shape.boundingBox!)) return;
                if (!shape.boundsTree) shape.computeBoundsTree();
                // A mesh's hierarchy is three-mesh-bvh's MeshBVH (computeBoundsTree on a mesh's
                // geometry), which casts a ray in the geometry's own true metres.
                const bvh = shape.boundsTree as import("three-mesh-bvh").MeshBVH, distances: number[] = [];
                for (const hit of bvh.raycast(ray, THREE.DoubleSide, 0, Infinity).map(found => found.distance).sort((a, b) => a - b))
                    if (!distances.length || hit - distances.at(-1)! > 1e-3) distances.push(hit);
                if (distances.length) hits.push({key, distances});
            };
            bodyShown.forEach(i => {
                const built = bodies.get(i);
                if (typeof built !== "object") { if (built !== "empty" && built !== "error") pending.push(`body:${i}`); return; }
                meet(`body:${i}`, built.body.mesh.geometry);
                if (built.beyond && beyondShown.has(i)) meet(`beyond:${i}`, built.beyond.mesh.geometry);
            });
            return {hits, pending};
        }
        // A sketched hole is drawn in the proposed holes' planned aquamarine (planned_color) over
        // the trace's dark rim, as a proposed hole is cased, and told apart from the designs by its
        // line: dashes SceneSketch.DASH_M long along a rim drawn whole, so it reads as a sketch. The
        // hole being edited is as wide as a best-ranked hole. Its stretches inside the shells and
        // bodies shown are aquamarine sleeves drawn through the bodies' surfaces, as a proposed
        // hole's stretch inside a deposit body is (syncCrossings).
        let sketched: DrillDrawn[] = [], sketchedKey = "";
        function sketch(drawings: SketchDrawing[]) {
            const key = JSON.stringify(drawings);
            if (key === sketchedKey) return;
            sketchedKey = key;
            for (const drawn of sketched) drawn.drop();
            sketched = [];
            const add = (drawn: DrillDrawn, order: number) => {
                for (const mesh of drawn.meshes) keyed(mesh, "", order + (mesh.renderOrder - ORDER.holes), LAYER.last);
                sketched.push(drawn);
            };
            const crossing = (made: Material3) => { stencil(made, 0, 0, THREE.NotEqualStencilFunc, MARKED | HOLE); };
            for (const d of drawings) {
                const radius = d.current ? ds.proposed_best_radius_m : ds.radius_m, minimum = ds.trace_minimum_px + (d.current ? 2 : 0);
                add(drillLine([d.path], ds.trace_halo_color, radius, minimum, ds.proposed_casing_px, {}, holeMark), ORDER.holes);
                if (d.dashes.length) add(drillLine(d.dashes, ds.planned_color, radius, minimum, 0, {}, holeMark), ORDER.holes + 0.1);
                if (d.sleeves.length) add(drillLine(d.sleeves, ds.planned_color, ds.proposed_target_radius_m, ds.trace_minimum_px + 4, ds.proposed_casing_px,
                    {depthTest: false, depthWrite: false, transparent: true}, crossing), CROSSING_ORDER);
            }
        }

        // ------------------------------------------------------------------ the measured line and the slice
        // The measured line, in the scene style's yellow green (measure), drawn through whatever
        // lies in front of it and after everything but the mark round the open feature.
        const MEASURE_ORDER = CROSSING_ORDER + 0.25;
        let measured: LineSet | null = null, measuredKey = "";
        function measure(points: Vec3[] | null) {
            const key = points && points.length === 2 ? points.flat().join(",") : "";
            if (key === measuredKey) return;
            dropLines(measured); measured = null; measuredKey = key;
            if (!key) return;
            measured = lineSet([points!.map(p => [p[0] + O[0], p[1] + O[1], p[2] + O[2]])], {colour: o.style.measure, weight: SceneLines.WEIGHTS.track, always: true}, "", MEASURE_ORDER);
        }
        // The slice as three.js's clipping planes, in the scene's coordinates with heights
        // exaggerated: a slab between two planes, or one plane above which everything is
        // cut away and a second that cuts nothing, so both take the same shader programs. A
        // dipping slab's normal tilts with the exaggeration, and three.js takes a plane's normal
        // to be of unit length, so the planes are scaled to make it so.
        let slice: Clip = {mode: 0};
        const planes = [new THREE.Plane(), new THREE.Plane()];
        function clip(next: Clip) { slice = next; }
        function syncSlice() {
            const c = slice;
            if (c.mode === 1) {
                const up = (c.nz ?? 0) / (frame?.vexag ?? 1), length = Math.hypot(c.n[0], c.n[1], up);
                const at = (c.n[0] * c.c[0] + c.n[1] * c.c[1] + (c.nz ?? 0) * (c.cz ?? 0)) / length, half = c.w / 2 / length;
                planes[0].normal.set(c.n[0] / length, c.n[1] / length, up / length); planes[0].constant = half - at;
                planes[1].normal.set(-c.n[0] / length, -c.n[1] / length, -up / length); planes[1].constant = half + at;
            } else if (c.mode === 2) {
                planes[0].normal.set(0, 0, -1); planes[0].constant = c.z * (frame?.vexag ?? 1);
                planes[1].normal.set(0, 0, 1); planes[1].constant = 1e30;
            }
            renderer.clippingPlanes = c.mode ? planes : [];
        }
        // Whether a point (scene-relative, in true metres) is kept by the slice, so it can be
        // picked.
        const kept = (p: ArrayLike<number>) => SceneTools.kept(slice, p[0], p[1], p[2]);

        // ------------------------------------------------------------------ showing
        function show(key: string, on: boolean) {
            const [kind, first] = key.split(":"), index = first === undefined ? -1 : +first;
            const set = (members: Set<number>) => { if (on) members.add(index); else members.delete(index); };
            if (kind === "body") set(bodyShown);
            else if (kind === "beyond") set(beyondShown);
            else if (kind === "edges") set(edgesShown);
            else if (kind === "hole") set(holeShown);
            else if (kind === "textured") set(texturedShown);
            else if (kind === "crossing") set(crossingShown);
            else if (key === "logs") logsShown = on;
            else if (kind === "overlay") set(overlayShown);
            else if (kind === "boundary") boundaryShown = on;
            else if (key === "ground") groundShown = on;
            else if (key === "shade") shadeDrapes = on;
            else if (kind === "geology") set(geologyShown);
            else if (key === "grid" || key === "floor" || key === "arrows") { if (on) framingShown.add(key); else framingShown.delete(key); }
            else if (kind === "dropper") set(droppersShown);
            else if (kind === "ground") {
                // The image shown before lets its picture go; one that could not be read is read
                // again when it is next chosen.
                const next = on ? index : groundImage === index ? -1 : groundImage;
                if (next !== groundImage && groundImage >= 0) releasePicture(groundImage);
                groundImage = next;
            }
            // A layer whose geometry could not be loaded is loaded again when it is next shown.
            if (!on && kind === "body" && bodies.get(index) === "error") bodies.delete(index);
            if (!on && kind === "textured" && texturedLayers.get(index) === "error") texturedLayers.delete(index);
        }
        function state(key: string): GeometryState {
            const [kind, first] = key.split(":");
            const built = kind === "body" ? bodies.get(+first) : kind === "textured" ? texturedLayers.get(+first) : kind === "ground" ? pictures.get(+first) : undefined;
            // A layer written into the page and shown waits for the surface decoder (readable).
            const waiting = !decoding && (kind === "body" ? bodyShown : kind === "textured" ? texturedShown : null)?.has(+first);
            return built === undefined ? (waiting ? "loading" : "idle") : built === "loading" || built === "error" ? built : "ready";
        }
        // A body or a geological surface below full opacity is drawn see-through (an isolation's
        // ghost among them, ``firm`` false: as faint at its rims as across its faces); the ground
        // below full opacity is laid see-through over what lies beneath it.
        function opacity(key: string, alpha: number, firm = true) {
            const match = /^(body|geology):(\d+)$/.exec(key);
            if (key === "ground") groundAlpha = alpha;
            if (!match) return;
            (match[1] === "body" ? bodyAlpha : geologyAlpha).set(+match[2], alpha);
            if (match[1] === "body" && firm) bodyFaint.delete(+match[2]);
            else if (match[1] === "body") bodyFaint.add(+match[2]);
        }
        // A body's fill: its solid and see-through materials take it at once; one not yet
        // installed takes it when it is.
        function colour(key: string, rgb: Colour) {
            const match = /^body:(\d+)$/.exec(key);
            if (!match) return;
            const i = +match[1], now = bodyColour.get(i) ?? S.bodies[i]?.colour;
            if (now && now.every((value, k) => value === rgb[k])) return;
            bodyColour.set(i, rgb);
            const built = bodies.get(i);
            if (typeof built !== "object") return;
            for (const mesh of [built.body.mesh, built.body.see]) (mesh.material as Lambert3).color.setRGB(toLinear(rgb[0]), toLinear(rgb[1]), toLinear(rgb[2]));
        }

        // ------------------------------------------------------------------ the outline
        // The feature whose details are open is outlined by its own surface three times more: once
        // to mark its silhouette in the stencil, untested for depth, then pushed out by the rim's
        // and the line's pixels together, in the line's colour, and last by the rim's alone, in
        // the rim's, both drawn only outside that silhouette. So the mark goes round the whole
        // feature wherever the ground or another body hides part of it.
        const selectedMask = stencil(material(PLAIN_VERTEX, "void main(){gl_FragColor=vec4(0.);}", {}, {colorWrite: false, depthTest: false, depthWrite: false, transparent: true}), SELECTED, SELECTED);
        const lineInflate = {value: OUTLINE_RIM_PX + OUTLINE_PX}, rimInflate = {value: OUTLINE_RIM_PX};
        const outside = (colour: number[], inflate: Uniform) => stencil(material(INFLATED_VERTEX, "uniform vec3 colour;void main(){gl_FragColor=vec4(colour,1.);}", {colour: {value: colour}, inflate},
            {depthTest: false, depthWrite: false, transparent: true}), SELECTED, 0, THREE.NotEqualStencilFunc, SELECTED);
        const selectedLine = outside(o.style.selection_line, lineInflate), selectedRim = outside(o.style.selection_rim, rimInflate);
        // ``shown``: whether what is outlined is drawn this frame, solid or see-through.
        let outlined: string | null = null, outlineMeshes: {shown: () => boolean; twins: Mesh3[]; own: Mesh3["geometry"] | null}[] = [];
        function outlineBy(shown: () => boolean, shape: Mesh3["geometry"], own: boolean) {
            const index = shape.index;
            // Pushed out of a closed surface, whichever way its faces turn.
            const out = index ? SceneShading.outwardSign(shape.attributes.position.array, index.array) : 1;
            lineInflate.value = (OUTLINE_RIM_PX + OUTLINE_PX) * out; rimInflate.value = OUTLINE_RIM_PX * out;
            outlineMeshes.push({shown, own: own ? shape : null,
                twins: [keyed(new THREE.Mesh(shape, selectedMask), "", ORDER.selectedMask, LAYER.last), keyed(new THREE.Mesh(shape, selectedLine), "", ORDER.selectedLine, LAYER.last),
                    keyed(new THREE.Mesh(shape, selectedRim), "", ORDER.selectedRim, LAYER.last)]});
        }
        const drawnNow = (made: Drawn) => () => made.mesh.visible || made.see.visible;
        // One piece of a shell's drawn surface (piece:<shell>:<piece>): its run of the surface's
        // triangles, with copies of the vertices they use, so it can be let go of when the outline
        // moves without touching the shell's own buffers; null where the pieces do not count the
        // surface.
        function pieceShape(key: string) {
            const match = /^piece:(\d+):(\d+)$/.exec(key), built = match ? bodies.get(+match[1]) : undefined;
            const pieces = match ? S.bodies[+match[1]]?.solid_pieces : undefined, k = match ? +match[2] : -1;
            if (typeof built !== "object" || !pieces || !(k < pieces.faces.length) || pieces.faces.reduce((sum, count) => sum + count, 0) * 3 !== built.faces.length) return null;
            const start = pieces.faces.slice(0, k).reduce((sum, count) => sum + count, 0) * 3, end = start + pieces.faces[k] * 3;
            const from = built.body.mesh.geometry.attributes, renumbered = new Map<number, number>(), index: number[] = [], positions: number[] = [], normals: number[] = [];
            for (let n = start; n < end; n++) {
                const vertex = built.faces[n];
                let at = renumbered.get(vertex);
                if (at === undefined) {
                    at = renumbered.size; renumbered.set(vertex, at);
                    positions.push(from.position.getX(vertex), from.position.getY(vertex), from.position.getZ(vertex));
                    normals.push(from.normal.getX(vertex), from.normal.getY(vertex), from.normal.getZ(vertex));
                }
                index.push(at);
            }
            return {shown: drawnNow(built.body), shape: geometry(new Float32Array(positions), normals, index)};
        }
        function outline(key: string | null) {
            if (key === outlined) return;
            for (const {twins, own} of outlineMeshes) { for (const twin of twins) root.remove(twin); own?.dispose(); }
            outlineMeshes = []; outlined = key;
            if (!key) return;
            if (key.startsWith("piece:")) { const piece = pieceShape(key); if (piece) outlineBy(piece.shown, piece.shape, true); return; }
            const match = /^(body|beyond):(\d+)$/.exec(key), built = match ? bodies.get(+match[2]) : undefined;
            if (typeof built !== "object") return;
            const made = match![1] === "body" ? built.body : built.beyond;
            if (made) outlineBy(drawnNow(made), made.mesh.geometry, false);
        }

        // ------------------------------------------------------------------ the camera and drawing
        const mvp = new THREE.Matrix4(), size = new THREE.Vector2(), buffer = new THREE.Vector2();
        function setCamera(next: SceneCameraFrame) {
            frame = next;
            camera.matrixWorldInverse.fromArray(next.view);
            camera.matrixWorld.copy(camera.matrixWorldInverse).invert();
            camera.projectionMatrix.fromArray(next.projection);
            camera.projectionMatrixInverse.copy(camera.projectionMatrix).invert();
            camera.near = next.near; camera.far = next.far;
            mvp.multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse);
            const v = next.view;
            shared.vexag.value = next.vexag; shared.pxm.value = next.pxm; shared.eye.value = next.eye; shared.right.value = next.right;
            // The world's east, north and up in view space: the view's first three columns.
            shared.east.value = [v[0], v[1], v[2]]; shared.north.value = [v[4], v[5], v[6]]; shared.up.value = [v[8], v[9], v[10]];
            shared.stipple.value = [1, next.pxm, next.vexag, o.stipple.px];
            // The key light turns with the camera: its direction in view space is
            // SceneShading.KEY_LIGHT, so in the world it is that direction turned back by the view's rotation.
            const k = SceneShading.KEY_LIGHT, d = [0, 4, 8].map(c => v[c] * k[0] + v[c + 1] * k[1] + v[c + 2] * k[2]);
            keyLight.position.set(d[0], d[1], d[2]);
            syncLook();
            root.scale.set(1, 1, next.vexag);
        }

        // A full-screen pass, drawn into ``target`` with ``made``.
        const passScene = new THREE.Scene(), passQuad = new THREE.Mesh(fullScreen()), passCamera = new THREE.PerspectiveCamera();
        passQuad.frustumCulled = false; passScene.add(passQuad);
        function pass(made: InstanceType<typeof THREE.RawShaderMaterial> | Material3, target: Target3 | null) {
            passQuad.material = made;
            renderer.setRenderTarget(target);
            renderer.render(passScene, passCamera);
        }
        const raw = (fragmentShader: string, uniforms: Record<string, Uniform>) => new THREE.RawShaderMaterial({vertexShader: PASS_VERTEX, fragmentShader, uniforms, depthTest: false, depthWrite: false});
        const lensUniforms = () => ({clip: {value: [1, 2]}, lens: {value: [1, 1, 0, 0]}, span: {value: 1}});
        const occlusionTaps = raw(SceneOcclusion.OCCLUSION, {...lensUniforms(), depth: {value: null}, full: {value: [1, 1]}, low: {value: [1, 1]}, reach: {value: 1}, scale: {value: 1}});
        const occlusionBlur = raw(SceneOcclusion.BLUR, {...lensUniforms(), source: {value: null}, axis: {value: [1, 0]}, size: {value: [1, 1]}});
        const nearest = {minFilter: THREE.NearestFilter, magFilter: THREE.NearestFilter, generateMipmaps: false};
        let occlusionTargets: {depth: Target3; a: Target3; b: Target3} | null = null;
        // The solids' ambient occlusion (SceneOcclusion's method, at half the frame's resolution):
        // the solids' depth drawn again without their ranks' steps, the occlusion's taps on it,
        // and its blur across and up; the solids' material reads it.
        function occlusionPasses(width: number, height: number) {
            let solids = false;
            bodies.forEach(built => { if (typeof built === "object") for (const made of [built.body, built.beyond]) if (made?.mesh.visible) solids = true; });
            if (!appearance.occlusion) solids = false;
            occlusion.occlusionOn.value = solids ? 1 : 0;
            if (!solids || !frame) return;
            const w = Math.max(1, Math.ceil(width / 2)), h = Math.max(1, Math.ceil(height / 2));
            if (!occlusionTargets) occlusionTargets = {depth: new THREE.WebGLRenderTarget(w, h, {...nearest, depthTexture: new THREE.DepthTexture(w, h)}),
                a: new THREE.WebGLRenderTarget(w, h, {...nearest, depthBuffer: false}), b: new THREE.WebGLRenderTarget(w, h, {...nearest, depthBuffer: false})};
            const t = occlusionTargets;
            if (t.a.width !== w || t.a.height !== h) for (const target of [t.depth, t.a, t.b]) target.setSize(w, h);
            renderer.setRenderTarget(t.depth); renderer.setClearColor(0x000000, 1); renderer.clear(true, true, false);
            camera.layers.set(LAYER.solids); scene.overrideMaterial = depthOnly;
            renderer.render(scene, camera);
            scene.overrideMaterial = null;
            const p = frame.projection, span = Math.log(frame.far / frame.near);
            const set = (uniforms: Record<string, Uniform>, values: Record<string, unknown>) => { for (const name in values) uniforms[name].value = values[name]; };
            for (const made of [occlusionTaps, occlusionBlur]) set(made.uniforms, {clip: [frame.near, frame.far], span, lens: [1 / p[0], 1 / p[5], p[8], p[9]]});
            // Pixels per metre at a metre from the eye, across the full frame's height.
            const scale = 0.5 * height * p[5];
            set(occlusionTaps.uniforms, {depth: t.depth.depthTexture, full: [width, height], low: [w, h], reach: SceneOcclusion.REACH_SHARE * frame.distance, scale});
            pass(occlusionTaps, t.a);
            for (const [from, to, axis] of [[t.a, t.b, [1, 0]], [t.b, t.a, [0, 1]]] as const) {
                set(occlusionBlur.uniforms, {source: from.texture, axis, size: [w, h]});
                pass(occlusionBlur, to);
            }
            // The solids' materials hold these very uniforms (bodyMaterial), so their values are
            // set in place.
            set(occlusion, {occlusion: t.a.texture, occlusionLow: [w, h], occlusionNear: frame.near, occlusionSpan: span});
        }
        // The see-through pass: weighted blended order-independent transparency (McGuire and
        // Bavoil, JCGT 2(2), 2013), so nested and
        // crossing shells need no sorting. The solids' depth and marks first, with their ranks'
        // steps, and the trenches' depth (a trench nearer the eye hides a section behind it),
        // then each
        // see-through surface's colour times its opacity added up (accumulation) and the share of
        // the light behind it that each lets through multiplied (revealage), into two targets that
        // share one depth and stencil; ``compose`` lays the result over the solids.
        let seeTargets: {accumulation: Target3; revealage: Target3} | null = null;
        const compose = material("void main(){gl_Position=vec4(position.xy,0.,1.);}",
            "uniform sampler2D accumulation;uniform sampler2D revealage;uniform vec2 size;void main(){vec2 uv=gl_FragCoord.xy/size;vec4 a=texture2D(accumulation,uv);float r=texture2D(revealage,uv).r;gl_FragColor=vec4(a.rgb/max(a.a,0.0001),1.-r);}",
            {accumulation: {value: null}, revealage: {value: null}, size: {value: [1, 1]}}, {depthTest: false, depthWrite: false, transparent: true, clipping: false});
        function seeThroughPasses(width: number, height: number) {
            if (!seeTargets) {
                const depthTexture = new THREE.DepthTexture(width, height);
                depthTexture.format = THREE.DepthStencilFormat; depthTexture.type = THREE.UnsignedInt248Type;
                const options = {...nearest, depthTexture, stencilBuffer: true};
                seeTargets = {accumulation: new THREE.WebGLRenderTarget(width, height, {...options, type: THREE.HalfFloatType}), revealage: new THREE.WebGLRenderTarget(width, height, options)};
            }
            const t = seeTargets;
            if (t.accumulation.width !== width || t.accumulation.height !== height) { t.accumulation.setSize(width, height); t.revealage.setSize(width, height); }
            const blend = (source: number, destination: number) => { for (const made of seeMaterials) Object.assign(made, {blendSrc: source, blendDst: destination}); };
            renderer.setRenderTarget(t.accumulation); renderer.setClearColor(0x000000, 0); renderer.clear(true, true, true);
            camera.layers.set(LAYER.ranked);
            renderer.render(scene, camera);
            camera.layers.set(LAYER.walls); scene.overrideMaterial = depthMarked;
            renderer.render(scene, camera);
            camera.layers.set(LAYER.front); scene.overrideMaterial = depthFront;
            renderer.render(scene, camera);
            scene.overrideMaterial = null;
            camera.layers.set(LAYER.see);
            seePass.value = 1; blend(THREE.OneFactor, THREE.OneFactor);
            renderer.render(scene, camera);
            renderer.setRenderTarget(t.revealage); renderer.setClearColor(0xffffff, 1); renderer.clear(true, false, false);
            seePass.value = 2; blend(THREE.ZeroFactor, THREE.OneMinusSrcAlphaFactor);
            renderer.render(scene, camera);
            seePass.value = 0;
            compose.uniforms.accumulation.value = t.accumulation.texture; compose.uniforms.revealage.value = t.revealage.texture; compose.uniforms.size.value = [width, height];
        }
        // What is drawn brought up to date with what the page shows; ``scale`` the times a CSS
        // pixel's device pixels are drawn larger (a snapshot's tiles), which the ground's contours
        // are drawn as wide as. Whether the see-through pass is drawn.
        function prepare(scale: number) {
            renderer.getSize(size);
            if (size.x !== frame!.width || size.y !== frame!.height) renderer.setSize(frame!.width, frame!.height, false);
            syncBodies(); syncTextured(); syncGeology();
            // The see-through pass also lays the sections and sample markers shown; without
            // ``blended`` they are drawn opaque, after the solids.
            const see = blended && (seeing || texturedSeeing || geologySeeing);
            syncGround(see, renderer.getPixelRatio() * scale); syncOverlays(); syncCut(); syncLogs(); syncCrossings(); syncFraming(); syncSlice();
            holeParts.forEach((part, i) => { for (const piece of part.pieces) for (const mesh of piece.meshes) mesh.visible = holeShown.has(i) && (!mesh.userData.tube || appearance.tubes); });
            showLines(boundary, boundaryShown);
            for (const {shown, twins} of outlineMeshes) { const on = shown(); for (const twin of twins) twin.visible = on; }
            // Below full ground opacity the halos are laid over the see-through ground.
            bodies.forEach(built => { if (typeof built === "object" && built.halos[1]) built.halos[1].renderOrder = groundAlpha < 1 ? ORDER.haloSee : ORDER.haloGlow; });
            renderer.info.reset();
            renderer.getDrawingBufferSize(buffer);
            SceneLines.frame(buffer.x, buffer.y, renderer.getPixelRatio() * scale, frame!.pxm);
            return see;
        }
        function paint(see: boolean) {
            if (see) seeThroughPasses(buffer.x, buffer.y);
            renderer.setRenderTarget(null); renderer.setClearColor(0x000000, 1); renderer.clear(true, true, true);
            camera.layers.set(LAYER.first); renderer.render(scene, camera);
            if (see) pass(compose, null);
            else if (!blended) { camera.layers.set(LAYER.see); renderer.render(scene, camera); }
            camera.layers.set(LAYER.last); renderer.render(scene, camera);
        }
        function redraw() {
            if (!frame) return;
            const see = prepare(1);
            occlusionPasses(buffer.x, buffer.y);
            paint(see);
        }
        // Row ``row`` (from the top) of the frame cut into ``k`` by ``k`` tiles, each drawn on the
        // canvas at its own size and ``copy(column)`` called while it is there: a picture ``k``
        // times the frame's size, drawn a canvas at a time, so the graphics card never holds more
        // than the screen does (the snapshot, SceneSnapshot). Each tile is the frame's camera with
        // its projection narrowed to the tile, so whatever keeps a size on the screen (a hole's
        // least width, a marker, a dot) is drawn k times as large, as is the picture; every line
        // (SceneLines) and the ground's contours are drawn k times as wide; and the solids'
        // occlusion is the whole frame's, worked out once before the row and read by each tile at
        // its place in it, so the tiles meet without a seam.
        function tileRow(row: number, k: number, copy: (column: number) => void) {
            if (!frame) return;
            const whole = frame, P = whole.projection;
            redraw();
            const see = prepare(k);
            for (let column = 0; column < k; column++) {
                // The tile's middle in the frame's normalised device coordinates, which the
                // narrowed projection moves to the middle of the canvas, k times as large.
                const cx = (2 * column + 1) / k - 1, cy = 1 - (2 * row + 1) / k, tile = Array.from(P);
                for (let c = 0; c < 4; c++) { tile[4 * c] = k * (P[4 * c] - cx * P[4 * c + 3]); tile[4 * c + 1] = k * (P[4 * c + 1] - cy * P[4 * c + 3]); }
                setCamera({...whole, projection: tile});
                occlusion.occlusionTile.value = [column * buffer.x, (k - 1 - row) * buffer.y, 1 / k];
                backdropRows.value = [cy, 1 / k];
                paint(see);
                copy(column);
            }
            occlusion.occlusionTile.value = [0, 0, 1];
            backdropRows.value = [0, 1];
            // The screen's frame back on the canvas, so the last tile is never shown.
            setCamera(whole);
            redraw();
        }

        // ------------------------------------------------------------------ picking
        const raycaster = new THREE.Raycaster(), pointer = new THREE.Vector2();
        raycaster.firstHitOnly = true;
        raycaster.layers.enableAll();
        // A point as drawn (scene-relative, heights exaggerated) on the screen: its pixel across and
        // down the canvas and its distance in front of the eye.
        function project(q: ArrayLike<number>, width: number, height: number) {
            const e = mvp.elements, x = q[0], y = q[1], z = q[2];
            const w = e[3] * x + e[7] * y + e[11] * z + e[15];
            if (w <= 1e-6) return null;
            return [((e[0] * x + e[4] * y + e[8] * z + e[12]) / w * 0.5 + 0.5) * width, (0.5 - (e[1] * x + e[5] * y + e[9] * z + e[13]) / w * 0.5) * height, w];
        }
        // A point in the scene's coordinates on the screen.
        const screen = (p: ArrayLike<number>, width: number, height: number) => project([p[0] - O[0], p[1] - O[1], (p[2] - O[2]) * (frame?.vexag ?? 1)], width, height);
        // How far a point on the screen lies from a triangle on it: 0 inside, else from its
        // nearest edge.
        function triangleGap(x: number, y: number, a: number[], b: number[], c: number[]) {
            const side = (p: number[], q: number[]) => (q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0]);
            const area = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]), s = [side(a, b), side(b, c), side(c, a)];
            if (Math.abs(area) > 1e-9 && (s.every(v => v >= 0) || s.every(v => v <= 0))) return 0;
            const edge = (p: number[], q: number[]) => {
                const dx = q[0] - p[0], dy = q[1] - p[1], L2 = dx * dx + dy * dy, t = L2 > 0 ? Math.max(0, Math.min(1, ((x - p[0]) * dx + (y - p[1]) * dy) / L2)) : 0;
                return Math.hypot(x - p[0] - t * dx, y - p[1] - t * dy);
            };
            return Math.min(edge(a, b), edge(b, c), edge(c, a));
        }
        // The hole trace, drill log, core pXRF track, point log, trench or outline the pointer
        // reaches, and the point on it: the one whose drawn edge lies nearest the pointer, within
        // 4 pixels of it, and of those under the pointer the one drawn nearest the eye.
        function nearestTrace(px: number, py: number, width: number, height: number, accept?: (key: string) => boolean) {
            const f = frame!;
            let best: ScenePick | null = null, gap = Infinity, near = Infinity;
            // ``apart`` the pixels from the pointer to the drawn edge, ``depth`` how far in front
            // of the eye the drawn surface lies there.
            const offer = (key: string, apart: number, depth: number, point: Vec3) => {
                if (apart > PICK_PX || apart > gap || (apart === gap && depth >= near) || !kept(point)) return;
                best = {key, triangle: -1, point}; gap = apart; near = depth;
            };
            const consider = (key: string, path: Vec3[], half: (metre: number) => number) => {
                if (accept && !accept(key)) return;
                let previous = screen(path[0], width, height);
                for (let k = 1; k < path.length; k++) {
                    const next = screen(path[k], width, height);
                    if (previous && next) {
                        const dx = next[0] - previous[0], dy = next[1] - previous[1], L2 = dx * dx + dy * dy;
                        const t = L2 > 0 ? Math.max(0, Math.min(1, ((px - previous[0]) * dx + (py - previous[1]) * dy) / L2)) : 0;
                        const d = Math.hypot(px - previous[0] - t * dx, py - previous[1] - t * dy), w = previous[2] + t * (next[2] - previous[2]), metre = w * f.pxm, drawn = half(metre);
                        const a = path[k - 1], b = path[k];
                        offer(key, Math.max(0, d - drawn), w - drawn * metre, [a[0] + t * (b[0] - a[0]) - O[0], a[1] + t * (b[1] - a[1]) - O[1], a[2] + t * (b[2] - a[2]) - O[2]]);
                    }
                    previous = next;
                }
            };
            holeParts.forEach((part, i) => { if (holeShown.has(i)) consider(`hole:${i}`, part.path, part.half); });
            // A log, track or point is picked while its hole is shown, so the logs of a hole whose
            // area is switched off are not.
            const view: DrillView = {eye: f.eye, right: f.right, pxm: f.pxm, vexag: f.vexag};
            if (logsShown) for (const item of o.logs().picks) {
                const m = item.mesh as DrillMesh | null;
                if (!m || item.hole === undefined || !holeShown.has(item.hole) || (accept && !accept(item.key))) continue;
                if (m.paths) {
                    const radius = m.radius ?? ds.radius_m, least = (m.minimum_px ?? ds.trace_minimum_px) / 2;
                    for (const path of m.paths) consider(item.key, path, metre => Math.max(radius / Math.max(metre, 1e-9), least));
                } else if (m.point) {
                    const at = screen(m.point, width, height);
                    if (!at) continue;
                    const drawn = ds.point_radius_m / Math.max(at[2] * f.pxm, 1e-9);
                    offer(item.key, Math.max(0, Math.hypot(px - at[0], py - at[1]) - drawn), at[2] - ds.point_radius_m, [m.point[0] - O[0], m.point[1] - O[1], m.point[2] - O[2]]);
                } else if (m.shape) {
                    // A track lies beside its trace where its vertex shader puts it (the CPU twin,
                    // SceneDrillLogs.trackPlace).
                    const P = m.shape.positions, N = m.shape.normals, U = m.shape.uvs ?? [], I = m.shape.indices, placed: Vec3[] = [], seen: (number[] | null)[] = [];
                    for (let v = 0; v < P.length / 3; v++) {
                        const q: Vec3 = [P[3 * v] - O[0], P[3 * v + 1] - O[1], (P[3 * v + 2] - O[2]) * f.vexag];
                        const at = SceneDrillLogs.trackPlace(q, [N[3 * v], N[3 * v + 1], N[3 * v + 2]], U[2 * v] ?? 0, view, ds);
                        placed.push(at); seen.push(project(at, width, height));
                    }
                    for (let k = 0; k + 2 < I.length; k += 3) {
                        const a = seen[I[k]], b = seen[I[k + 1]], c = seen[I[k + 2]];
                        if (!a || !b || !c) continue;
                        const apart = triangleGap(px, py, a, b, c);
                        if (apart > PICK_PX) continue;
                        const centre = [0, 1, 2].map(j => (placed[I[k]][j] + placed[I[k + 1]][j] + placed[I[k + 2]][j]) / 3);
                        offer(item.key, apart, (a[2] + b[2] + c[2]) / 3, [centre[0], centre[1], centre[2] / f.vexag]);
                    }
                }
            }
            // A trench is reached as far as its rim: its openings' centre-lines on the ground,
            // each half its width wide and the rim's drawn half width more.
            const rimReach = SceneLines.reach(SceneLines.WEIGHTS.track);
            texturedLayers.forEach((built, i) => {
                if (!trenchShown(built, i)) return;
                const trench = S.textured![i].trench!;
                for (const opening of trench.openings ?? (trench.footprint ? [trench.footprint] : []))
                    consider(`trench:${i}`, opening.line.map(p => [p[0], p[1], o.groundZ(p[0], p[1])] as Vec3), metre => opening.half_width_m / Math.max(metre, 1e-9) + rimReach);
            });
            // An outline is reached as far as it is drawn, its core and casing.
            overlays.forEach((built, oi) => {
                if (!overlayShown.has(oi) || typeof built !== "object") return;
                const reach = SceneLines.reach(built.weight);
                ringPaths.forEach((path, key) => { if (key.startsWith(`overlay:${oi}:`)) consider(key, path, () => reach); });
            });
            return best as ScenePick | null;
        }
        // The surfaces shown that a ray picks, by their bounding volume hierarchies; a sample
        // marker, which its vertex shader grows far off, is picked where it is drawn
        // (nearestMarker).
        function surfaces(accept?: (key: string) => boolean) {
            const found: Mesh3[] = [];
            root.updateMatrixWorld();
            root.traverseVisible(child => {
                const key = child.userData.key as string | undefined, mesh = child as Mesh3;
                if (!pickable(key) || !mesh.isMesh || !mesh.frustumCulled && key!.startsWith("textured:") || (accept && !accept(key!))) return;
                found.push(mesh);
            });
            return found;
        }
        // The nearest surface the ray meets where the slice keeps it.
        function cast(candidates: Mesh3[]) {
            for (const mesh of candidates) if (!mesh.geometry.boundsTree) mesh.geometry.computeBoundsTree();
            raycaster.firstHitOnly = !slice.mode;
            const vexag = frame?.vexag ?? 1;
            return raycaster.intersectObjects(candidates, false).find(hit => kept([hit.point.x, hit.point.y, hit.point.z / vexag])) ?? null;
        }
        // The sample marker drawn under a point on the screen nearest the eye, placed as its
        // vertex shader places it (the CPU twin of MARKER_GLSL), and its distance from the eye.
        function nearestMarker(px: number, py: number, width: number, height: number, accept?: (key: string) => boolean) {
            const f = frame!, eye = f.eye;
            let best: {pick: ScenePick; distance: number} | null = null;
            texturedLayers.forEach((built, i) => {
                if (typeof built !== "object" || !built.marker || !built.meshes[0].visible || (accept && !accept(`textured:${i}`))) return;
                const position = built.shape.attributes.position.array, offset = built.shape.attributes.normal.array, index = built.shape.index!.array;
                const placed: number[][] = [], seen: (number[] | null)[] = [];
                for (let v = 0; v < position.length / 3; v++) {
                    const n = [offset[3 * v], offset[3 * v + 1], offset[3 * v + 2]], q = [position[3 * v], position[3 * v + 1], position[3 * v + 2] * f.vexag], r = Math.hypot(n[0], n[1], n[2]);
                    const b = [q[0] - n[0], q[1] - n[1], q[2] - (n[2] + r / 3) * f.vexag];
                    const grow = Math.max(1, 0.5 * TX.markerPx * Math.max(Math.hypot(eye[0] - b[0], eye[1] - b[1], eye[2] - b[2]), 1e-6) * f.pxm / built.marker);
                    const at = [0, 1, 2].map(k => b[k] + (q[k] - b[k]) * grow);
                    placed.push(at); seen.push(project(at, width, height));
                }
                for (let k = 0; k + 2 < index.length; k += 3) {
                    const a = seen[index[k]], b = seen[index[k + 1]], c = seen[index[k + 2]];
                    if (!a || !b || !c || triangleGap(px, py, a, b, c) > 0) continue;
                    const centre = [0, 1, 2].map(j => (placed[index[k]][j] + placed[index[k + 1]][j] + placed[index[k + 2]][j]) / 3);
                    if (!kept([centre[0], centre[1], centre[2] / f.vexag])) continue;
                    const distance = Math.hypot(centre[0] - eye[0], centre[1] - eye[1], centre[2] - eye[2]);
                    if (!best || distance < best.distance) best = {pick: {key: `textured:${i}`, triangle: k / 3, point: [centre[0], centre[1], centre[2] / f.vexag]}, distance};
                }
            });
            return best as {pick: ScenePick; distance: number} | null;
        }
        // What is drawn under a point on the screen, nearest the eye: a hole's trace, a log, a
        // trench or an outline within reach of it first (a trench at the point of its channel under the pointer, where one is), then the
        // surfaces and sample markers.
        function pick(x: number, y: number, accept?: (key: string) => boolean): ScenePick | null {
            if (!frame) return null;
            const rect = canvas.getBoundingClientRect();
            if (x < rect.left || y < rect.top || x >= rect.right || y >= rect.bottom) return null;
            const px = x - rect.left, py = y - rect.top, f = frame;
            pointer.set(px / rect.width * 2 - 1, 1 - py / rect.height * 2);
            raycaster.setFromCamera(pointer, camera);
            const found = (hit: NonNullable<ReturnType<typeof cast>>, key = hit.object.userData.key as string): ScenePick => ({key, triangle: hit.faceIndex ?? -1, point: [hit.point.x, hit.point.y, hit.point.z / f.vexag]});
            const trace = nearestTrace(px, py, rect.width, rect.height, accept);
            if (trace) {
                const channel = /^trench:(\d+)$/.exec(trace.key), built = channel ? texturedLayers.get(+channel[1]) : undefined, inside = typeof built === "object" && built.meshes[0].visible ? cast(built.meshes) : null;
                return inside ? found(inside, trace.key) : trace;
            }
            const hit = cast(surfaces(accept)), marker = nearestMarker(px, py, rect.width, rect.height, accept);
            if (marker && (!hit || marker.distance < hit.distance)) return marker.pick;
            return hit ? found(hit) : null;
        }
        // Each shown surface's bounding volume hierarchy, built one surface a task after a frame,
        // so the first pick need not wait for it.
        function prepareBounds() {
            const pending = surfaces().map(mesh => mesh.geometry).filter(shape => !shape.boundsTree);
            const next = () => { const shape = pending.shift(); if (!shape) return; if (!shape.boundsTree) shape.computeBoundsTree(); setTimeout(next, 0); };
            setTimeout(next, 0);
        }

        return {
            show, opacity, colour, reshape, pick, setCamera, redraw, tileRow, outline, prepareBounds, state, clip, measure,
            cross, sketch,
            /** Loads still in flight: images, geometry and rings in files beside the page, and the
                surface decoder while it compiles (the layers written into the page wait for it). */
            pending: () => loading + (decoding ? 0 : 1),
            /** Whether see-through surfaces are blended (``blended``); else they are drawn opaque. */
            transparency: blended,
            /** What the last frame drew, over all its renderings, and what is on the graphics card,
                for measuring; ``samples`` the canvas's multisampling. */
            stats: () => ({calls: renderer.info.render.calls, triangles: renderer.info.render.triangles, geometries: renderer.info.memory.geometries, textures: renderer.info.memory.textures,
                programs: renderer.info.programs?.length ?? 0, samples: o.context.getParameter(o.context.SAMPLES) as number}),
            outlined: () => outlined,
            /** The reader's switches under Display (SceneLook): a body drawn from its cells is
                drawn again when how it is drawn changes. */
            look: (next: typeof SceneLook.DEFAULTS) => {
                const before = appearance.bodies;
                Object.assign(appearance, next);
                if (appearance.bodies !== before) records.forEach((_, i) => { if (S.bodies[i].cell_mask) reshape(`body:${i}`); });
            },
            /** The ground cut open over the body in focus: a disc of ``radius`` metres about
                ``centre`` (east, north), or none. */
            focus: (cut: {centre: number[]; radius: number} | null) => {
                shared.focusCut.value = cut ? [cut.centre[0] - O[0], cut.centre[1] - O[1], cut.radius, 1] : [0, 0, 0, 0];
            },
            highlight,
            /** What a layer the page draws of its own (scene_section, scene_volume) is made with:
                the engine's materials (``material``, the solids' ``bodyMaterial``), its stencil
                and depth steps, a place in the scene (``add`` as ``keyed`` places a layer,
                scene-relative in true metres, its heights exaggerated with everything else's;
                ``remove``), the renderings and order things are drawn in, the stencil bit the
                ground over the solids is laid over (``MARKED``), a colour as the solids take it
                (``toLinear``), the scene style, the dots of a part beyond the depth of
                investigation and the largest texture the device takes. */
            layers: {material, bodyMaterial, stencil, behind, add: keyed, remove: (object: Object3) => { root.remove(object); },
                LAYER, ORDER, MARKED, toLinear, style: o.style, stipple: o.stipple.glsl, maxTexture: renderer.capabilities.maxTextureSize},
            /** The pieces each hole is drawn with, for measuring: its trace, then its sleeves, each
                with its colour, its radius in metres, its casing's pixels on each side (0 for
                none) and its tube's count of triangle indices. */
            holeSymbols: () => [...holeParts].map(([hole, part]) => ({hole, tubes: part.pieces.map(piece => ({colour: piece.colour, radius: piece.radius, casing: piece.casing,
                casingColour: (piece.meshes.find(mesh => !mesh.userData.tube)?.material as Material3 | undefined)?.uniforms.lineCasing?.value ?? null,
                indices: piece.tubes.reduce((sum, tube) => sum + (tube.geometry.index?.count ?? 0), 0)}))})),
        } satisfies SceneEngineApi & Record<string, unknown>;
    }
    return {context, create};
})();
