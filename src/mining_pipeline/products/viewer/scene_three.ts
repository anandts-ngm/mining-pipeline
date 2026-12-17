// scene_three.js is generated from scene_three.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The 3-D view, drawn by three.js (the global THREE of vendor_three.js), the move the owner
   decided on 4 December 2026: the ground as grey relief, cut open over the trenches shown, the
   shells and the deposit bodies as their model cells with their glow, the sections, sample
   markers and trenches with their rims, the drill holes with their logs, core pXRF tracks and
   stretches inside the deposit bodies, the geological surfaces, the ground grid, the floor and
   the depth droppers, the outlines and the mapped geology on the ground, the
   slice, the measured line, the sketched holes and where a line crosses the bodies shown,
   picking, and an outline round the feature whose details are open; the solids lit as the
   colour study of that day proposed, the bodies and shells see-through at the reader's opacity
   and isolation's ghosts, the cells beyond a model's depth of investigation and a model's
   ensemble layers faint, and the ground at any opacity. The page around it (scene_page) keeps
   the layer tree, the legend, the camera, the labels and the details, and reads no layer's
   geometry for itself.

   It draws what the view's drawing standard lets it draw (the owner's decisions of 9 December
   2026): model cells, measurements and mapped or designed vectors as they are, every body on its
   cells' faces (SceneCellBodies); only the terrain (triangles between the DEM's cell heights), the
   holes' paths and the relief's shading are interpolated, and nothing is smoothed. The ground
   takes one picture of the ground at a time, the satellite picture (the owner's decision of 11
   December 2026), and over it any of the magnetic grids, each at its own opacity (the owner's
   decision of 17 December 2026), each drawn pixel by pixel as every image is. It draws with the
   GLSL the rest of the view holds: every line, a hole's trace and sleeves, the outlines, the
   boundary, the trenches' lines and rims, the frame and the measured line (SceneLines), a hole's
   tracks (SceneDrillLogs.GLSL), the sample markers' growth far off and the trenches' cut in the
   ground (ThreeEngineOptions) and the plain light of markers (SceneShading); its fixed colours are
   the scene style's (color_ramps.scene_style). Positions are scene-relative and in true metres;
   one group stretches every height by the vertical exaggeration, so the camera's matrices are
   those the page works out (SceneCamera). The solids are lit in linear light and write sRGB
   themselves; every other shader works in sRGB, as the legends hold their colours, and three.js
   writes the result to the canvas unconverted (an output colour space of linear sRGB is three.js's
   "no conversion"). So a colour drawn unlit is its legend's colour exactly. Every surface is drawn
   from both sides. Edges are smoothed by the canvas's multisampling. */
const SceneThree = (() => {
    type Mesh3 = InstanceType<typeof THREE.Mesh>;
    type Material3 = InstanceType<typeof THREE.ShaderMaterial>;
    type Lambert3 = InstanceType<typeof THREE.MeshLambertMaterial>;
    type Lines3 = InstanceType<typeof THREE.LineSegments>;
    type Target3 = import("three").WebGLRenderTarget;
    type Object3 = Mesh3 | Lines3 | InstanceType<typeof THREE.Line> | InstanceType<typeof THREE.Points>;
    type Uniform = {value: unknown};

    // The stencil's bits. MARKED where a solid or a see-through body is drawn, which the ground
    // is laid over at the ground opacity over solids; HALO where a glowing body's halo faces the
    // eye unhidden by any solid in front of it; GLOWING where the glowing body itself is drawn,
    // solid or see-through, which its halo leaves alone. HOLE where a drill hole is drawn, which
    // the ground leaves to it, so a hole shows whole through the ground. SELECTED where the
    // feature whose details are open lies on the screen, which its outline goes round; HOVERED
    // where the body under the pointer does, which its lighter outline goes round.
    const MARKED = 1, HALO = 2, GLOWING = 4, HOLE = 8, SELECTED = 16, HOVERED = 32;
    // A frame is drawn in renderings, each drawing the objects of its layer (redraw). ``first``:
    // the backdrop, the solids, the marks the see-through bodies leave in the stencil and the
    // halos' marks. Then the see-through bodies, drawn apart, are laid over them. ``last``: the
    // holes, the ground, the halos, the lines on the ground, the see-through ground and the
    // outline of the feature whose details are open. ``ranked``: the solids again, for their
    // depth and marks alone, with their ranks' steps as the frame draws them (the see-through
    // pass's); ``see``: the see-through bodies, and the ground over the solids while any is
    // shown; ``walls``: the geological surfaces again, which hide a see-through body behind them
    // as the solids do; ``front``: the trenches' channels again, which hide a see-through
    // surface behind them too, drawn from the side they are seen from alone and marking nothing.
    const LAYER = {first: 0, last: 1, see: 3, walls: 4, front: 5, ranked: 6};
    // The order things are drawn in within a rendering. three.js draws every opaque object
    // before any blended one, each by this order. The halos' stencil is set after the solids and
    // before the ground, so only a solid hides a halo; the ground over the solids, the halos and
    // the lines are blended after the opaque ground, the lines after them so nothing fades them;
    // below full opacity the ground is laid over the lines and the halos after it; the mark
    // round the body under the pointer, then the one round the feature whose details are open
    // last of all, each its rim over its line.
    const ORDER = {backdrop: -10, solid: 0, mark: 1, haloMask: 2, holes: 4, ground: 5, groundOver: 6, haloGlow: 7, lines: 8,
        groundDepth: 9, groundSee: 10, haloSee: 11, hoveredMask: 11.5, hoveredLine: 11.6, hoveredRim: 11.7, selectedMask: 12, selectedLine: 13, selectedRim: 14};
    // The light of the solids (the colour study of 4 December 2026): matte, as three.js's Lambert
    // material is (no highlight), lit in linear light by a key light of LIGHT.key carried with
    // the camera from the viewer's upper right (SceneShading.KEY_LIGHT) and a neutral hemisphere
    // light of LIGHT.sky above and LIGHT.ground below. A face square to the key light whose sky
    // share is 0.8 takes exactly its colour (0.5 + 0.3 + 0.25 x 0.8 = 1), and a face lit head-on
    // takes its swatch's colour from a level to a plan view within 1.2 CIEDE2000. The light is
    // written as sRGB with no tone mapping: three.js's NeutralToneMapping moves a swatch lit
    // head-on by up to 7.6 CIEDE2000 and an unlit colour by up to 7.0, and the shoulder of the
    // Khronos PBR Neutral tone mapper from 0.9 moves the brightest swatches by up to 1.3 even
    // under exactly that light. three.js's lights are physical: a Lambert surface reflects its
    // colour over pi of what falls on it, so each strength is given times pi.
    const LIGHT = {key: 0.5, sky: 0.55, ground: 0.3};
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
    // it crosses a bright body, and white says glow. The body under the pointer is marked in the
    // same two tones at half the line's width and two thirds of the rim's, HOVER_PX and
    // HOVER_RIM_PX, so the feature whose details are open stays the plainest mark.
    const OUTLINE_PX = 3, OUTLINE_RIM_PX = 1.5, HOVER_PX = 1.5, HOVER_RIM_PX = 1;
    const PLAIN_VERTEX = "void main(){gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}";
    // A surface pushed out along its normals by ``inflate`` pixels: a glowing body's halo and the
    // outline round the feature whose details are open.
    const INFLATED_VERTEX = `uniform float vexag;uniform float pxm;uniform float inflate;varying vec3 vn;varying vec3 vpos;
void main(){vec4 world=modelMatrix*vec4(position,1.);vec3 n=normalize(vec3(normal.xy,normal.z/vexag));vec3 q=world.xyz+n*inflate*length(cameraPosition-world.xyz)*pxm;vec4 seen=viewMatrix*vec4(q,1.);vpos=seen.xyz;vn=mat3(viewMatrix)*n;gl_Position=projectionMatrix*seen;}`;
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
        // The canvas's pixels for each of the page's: the screen's own while the camera rests, so
        // at 150 % scaling it has 1.5 times the page's pixels across and up rather than being
        // enlarged by the browser, and one while the camera moves (redraw), never more than the
        // screen's. Only how many pixels the graphics card fills changes: the geometry, the
        // colours and every line's width on the screen are the same.
        const fullRatio = () => window.devicePixelRatio || 1;
        const MOVING_RATIO = 1;
        renderer.setPixelRatio(fullRatio());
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
        // reads eye, right and pxm) and the world's up, east and north in view space.
        const shared = {
            vexag: {value: 1}, pxm: {value: 0}, eye: {value: [0, 0, 1]}, right: {value: [1, 0, 0]},
            up: {value: [0, 0, 1]}, east: {value: [1, 0, 0]}, north: {value: [0, 1, 0]},
            unprojection: {value: camera.projectionMatrixInverse},
            // Where the ground is cut open over the body in focus (east, north, radius, 1 while
            // it is).
            focusCut: {value: [0, 0, 0, 0]},
        };
        // How faint the view draws what it holds less firmly (the owner's decisions of 9 December
        // 2026), as shares of the opacity it is drawn at: the cells of a body, shell, volume or
        // section beyond its model's judged depth of investigation, and a model's ensemble layers
        // (a certain core or widest extent), so the shell itself reads first.
        const FAINT = {beyond: S.faint?.beyond_doi ?? 0.3, ensemble: S.faint?.ensemble ?? 0.35};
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
        // itself (0). Every see-through surface weighs alike, whatever its distance.
        const SEE_OUTPUT = "gl_FragColor=transparencyPass==1?vec4(rgb*a,a):transparencyPass==2?vec4(a):vec4(rgb,a);";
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
        const pickable = (key: string | undefined) => !!key && /^(body|fill|geology|ground|textured|trench|section)(:|$)/.test(key);


        // The backdrop: the scene style's gradient from slate at the top of the view to a dark
        // foot (backdrop_top and backdrop_bottom), behind everything and writing no depth.
        // ``rows`` places a tile of a snapshot (tileRow) in the frame: the frame's height at the
        // tile's middle and the tile's share of the frame's height; (0, 1) on the screen.
        const fullScreen = () => geometry(new Float32Array([-1, -1, 0, 3, -1, 0, -1, 3, 0]));
        const backdropRows = {value: [0, 1]};
        const backdrop = new THREE.Mesh(fullScreen(),
            material("uniform vec2 rows;varying float t;void main(){t=(rows.x+position.y*rows.y)*.5+.5;gl_Position=vec4(position.xy,1.,1.);}",
                "uniform vec3 top;uniform vec3 foot;varying float t;void main(){gl_FragColor=vec4(mix(foot,top,t),1.);}",
                {top: {value: o.style.backdrop_top}, foot: {value: o.style.backdrop_bottom}, rows: backdropRows}, {depthTest: false, depthWrite: false, clipping: false}));
        backdrop.frustumCulled = false; backdrop.renderOrder = ORDER.backdrop; scene.add(backdrop);

        // The lights. The key light's direction is set from the camera each frame (setCamera); the
        // hemisphere's sky is the world's up. Both light every rendering's Lambert materials.
        const keyLight = new THREE.DirectionalLight(0xffffff, LIGHT.key * Math.PI), skyLight = new THREE.HemisphereLight(0xffffff, 0xffffff, LIGHT.sky * Math.PI);
        skyLight.groundColor.setRGB(LIGHT.ground / LIGHT.sky, LIGHT.ground / LIGHT.sky, LIGHT.ground / LIGHT.sky);
        skyLight.position.set(0, 0, 1);
        for (const light of [keyLight, skyLight]) { light.layers.enableAll(); scene.add(light); }

        // ------------------------------------------------------------------ the ground
        const G = o.ground;
        let groundShown = true, groundAlpha = 1, loading = 0;
        // Every surface is read with meshoptimizer's decoder, whose WebAssembly compiles as the
        // page opens (o.decoderReady); the frame drawn meanwhile is drawn again once it is ready,
        // at once rather than at the page's next frame: the layers written into the page are made
        // in that frame, before any body whose cells waited for the decoder too, and of two things
        // of one rank that meet in depth, the one made first is drawn first, so the view is the
        // same however the page schedules its frames.
        let decoding = false;
        o.decoderReady.then(() => { decoding = true; o.changed(true); }, () => undefined);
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
        // What arrives a piece at a time (each body's cells) draws the view again once, a frame
        // after the last of a burst, not once for each.
        let soon: ReturnType<typeof setTimeout> | null = null;
        const changedSoon = () => { soon ??= setTimeout(() => { soon = null; o.changed(); }, 16); };
        type Ground = {opaque: Mesh3; over: Mesh3; overSee: Mesh3; depth: Mesh3; see: Mesh3};
        let ground: Ground | null = null;
        // The ground is not drawn over a trench shown, so its channel shows open: the page's
        // TRENCH_CUT_GLSL, reading the byte textures the page lays the trenches' legs in
        // (syncCut). Before any trench is shown each holds one texel, and cutGrid.w 0 leaves
        // nothing out.
        const T = o.trenches;
        const byteTexture = (image: ByteImage) => { const made = new THREE.DataTexture(image.data, image.width, image.height); made.needsUpdate = true; return made; };
        const noCut = () => byteTexture({width: 1, height: 1, data: new Uint8Array(4)});
        const cut = {cutCells: {value: noCut()}, cutList: {value: noCut()}, cutSegs: {value: noCut()}, cutGrid: {value: [0, 0, 1, 0]}, cutSize: {value: [1, 1, 1, 1]}, cutRows: {value: 1}};
        // The ground is the grey relief, unlit by anything but the sun, which shades it. Its normal
        // is taken at the vertical exaggeration (its height's slope stretched by it).
        //
        // Laid on it are the picture of the ground the reader chose, the satellite picture
        // (licence_scene.ground_picture, the owner's decision of 11 December 2026), and over that
        // each magnetic grid shown, in its colours (licence_scene.magnetic_pictures) and at its own
        // opacity, in the order they are listed (the owner's decision of 17 December 2026): one
        // slot each (``PictureSlot``), the first the picture of the ground's. Each lies over its
        // extent (``box``, west, south, east, north, scene-relative), read north row first as it
        // is stored, what lies beneath it showing beyond it and wherever it holds no value. Each
        // is lit by the same sun as the relief, in linear light over the light flat ground
        // receives, as the packages shade their satellite backgrounds (satellite_background):
        // flat ground keeps the image's colours, a slope turned to the sun brightens and one
        // turned away darkens, so the relief still reads through it. Its colours are stored times
        // their opacity, so a clear pixel adds no colour to those filtered with it, and the shader
        // divides the opacity out again. A grid laid at less than full opacity is mixed with what
        // lies beneath it, so its colours then match its scale only at full opacity.
        const GROUND_VERTEX = "uniform float vexag;varying vec3 wp;varying vec3 gn;void main(){vec4 world=modelMatrix*vec4(position,1.);wp=vec3(world.xy,world.z/vexag);gn=vec3(normal.xy,normal.z/vexag);gl_Position=projectionMatrix*viewMatrix*world;}";
        const relief = o.relief, flatLight = relief.shadow + (1 - relief.shadow) * Math.max(relief.sun[2], 0);
        // The pictures that may lie on the ground (``picture:k``): the pictures of the ground,
        // of which one at a time takes the first slot, and the magnetic grids, a slot each.
        const PICTURES = (S.surfaces ?? []).filter(record => record.category === "ground" && !!record.image);
        const isPhoto = (record: SceneSurface) => record.image_kind === "picture";
        const GRIDS = PICTURES.flatMap((record, k) => isPhoto(record) ? [] : [k]);
        const slotOf = (k: number) => isPhoto(PICTURES[k]) ? 0 : 1 + GRIDS.indexOf(k);
        const SLOTS = 1 + GRIDS.length;
        // Each slot's image is sampled wherever the ground is drawn and its weight is zero where
        // it is not laid, so every sample is taken in uniform control flow and the mipmap level is
        // read as the neighbouring pixels read it.
        const GROUND_FRAGMENT = `${T.glsl}
${Array.from({length: SLOTS}, (_, k) => `uniform sampler2D map${k};uniform vec4 box${k};uniform float weight${k};`).join("")}
uniform vec3 relief;uniform vec3 sun;uniform float alpha;uniform int transparencyPass;uniform vec4 focusCut;varying vec3 wp;varying vec3 gn;
vec3 linearOf(vec3 c){return mix(c/12.92,pow((c+.055)/1.055,vec3(2.4)),step(.04045,c));}
vec3 srgbOf(vec3 c){return mix(c*12.92,1.055*pow(c,vec3(1./2.4))-.055,step(.0031308,c));}
vec3 laid(vec3 rgb,sampler2D map,vec4 box,float weight,float light){vec2 uv=vec2((wp.x-box.x)/(box.z-box.x),1.-(wp.y-box.y)/(box.w-box.y));
 vec4 c=texture2D(map,clamp(uv,0.,1.));
 if(weight<=0.||c.a<=0.||uv.x<0.||uv.x>1.||uv.y<0.||uv.y>1.)return rgb;
 return mix(rgb,srgbOf(min(linearOf(min(c.rgb/c.a,1.))*(light/${flatLight.toFixed(4)}),1.)),c.a*weight);}
void main(){if(inCut(wp.xy))discard;if(focusCut.w>.5&&distance(wp.xy,focusCut.xy)<focusCut.z)discard;
 float light=${relief.shadow.toFixed(3)}+${(1 - relief.shadow).toFixed(3)}*max(dot(normalize(gn),sun),0.);
 vec3 rgb=relief*light;
 ${Array.from({length: SLOTS}, (_, k) => `rgb=laid(rgb,map${k},box${k},weight${k},light);`).join("")}
 float a=alpha;if(a<=0.)discard;${SEE_OUTPUT}}`;
        // A slot's picture (``want``, none at -1) is read the first time it is shown and let go
        // while it is hidden, another takes its slot or the ground is not drawn (syncGround), so
        // each slot holds one image at most. Meanwhile, or where it could not be read, what lies
        // beneath it shows. One that could not be read is read again once it has been hidden and
        // shown. A fill of the mapped geology takes no picture.
        type PictureSlot = {map: {value: InstanceType<typeof THREE.Texture> | null}; box: {value: number[]}; weight: {value: number};
            want: number; held: number; failed: boolean; load: object | null; opacity: number};
        const slots: PictureSlot[] = Array.from({length: SLOTS}, () => ({map: {value: null}, box: {value: [0, 0, 1, 1]}, weight: {value: 0},
            want: -1, held: -1, failed: false, load: null, opacity: 1}));
        const uniformsOf = (made: PictureSlot[]) => Object.fromEntries(made.flatMap((slot, k) => [[`map${k}`, slot.map], [`box${k}`, slot.box], [`weight${k}`, slot.weight]]));
        const look = uniformsOf(slots);
        const noPicture = () => uniformsOf(Array.from({length: SLOTS}, () => ({map: {value: null}, box: {value: [0, 0, 1, 1]}, weight: {value: 0},
            want: -1, held: -1, failed: false, load: null, opacity: 1})));
        const anisotropy = Math.min(16, renderer.capabilities.getMaxAnisotropy());
        // Drawn as a section's image is (texturedTexture): close up each pixel is a block of its
        // own colour, never blended with its neighbours, as every image in the view is (the
        // owner's decision of 11 December 2026), though the packages and QGIS blend a picture
        // between its pixels (image_kinds.ImageKind.PICTURE); far off it is read between mipmap
        // levels, anisotropically when seen at a slant, so a licence-wide view does not shimmer.
        function pictureTexture(image: HTMLImageElement) {
            const texture = new THREE.Texture(image);
            texture.flipY = false; texture.premultiplyAlpha = true;
            texture.magFilter = THREE.NearestFilter; texture.minFilter = THREE.LinearMipmapLinearFilter;
            texture.generateMipmaps = true; texture.anisotropy = anisotropy;
            return uploadedOnce(texture, image);
        }
        function loadPicture(slot: PictureSlot) {
            if (slot.held !== slot.want) { releasePicture(slot); slot.failed = false; }
            const record = PICTURES[slot.want];
            if (!record || slot.map.value || slot.load || slot.failed) return;
            const token = {}, [west, south, east, north] = record.extent;
            slot.load = token; slot.held = slot.want; loading++;
            const finish = (image: HTMLImageElement | null) => {
                loading--;
                if (slot.load === token) {
                    slot.load = null;
                    if (image) {
                        slot.map.value = pictureTexture(image); slot.weight.value = slot.opacity;
                        slot.box.value = [west - O[0], south - O[1], east - O[0], north - O[1]];
                    } else slot.failed = true;
                }
                o.changed();
            };
            SceneAssets.load<string>(record.image).then(uri => {
                if (slot.load !== token) { finish(null); return; }
                const image = new Image();
                image.onload = () => finish(image);
                image.onerror = () => finish(null);
                image.src = uri;
            }, () => finish(null));
        }
        function releasePicture(slot: PictureSlot) {
            slot.load = null; slot.held = -1;
            slot.map.value?.dispose(); slot.map.value = null; slot.weight.value = 0;
        }
        function pictureState(slot: PictureSlot): GeometryState {
            return slot.load ? "loading" : slot.failed ? "error" : slot.map.value ? "ready" : "idle";
        }
        // The ground's shape: the page's ground mesh over the terrain (its nodes, normals and the
        // cells the terrain covers); none without terrain.
        function groundShape() {
            if (!G) return null;
            const index: number[] = [];
            for (let j = 0; j < G.ny - 1; j++) for (let i = 0; i < G.nx - 1; i++) {
                if (!G.supported[j * (G.nx - 1) + i]) continue;
                const a = j * G.nx + i, b = a + 1, c = a + G.nx, d = c + 1;
                index.push(a, b, d, a, d, c);
            }
            const nodes = G.nodes();
            return geometry(local(nodes.positions), nodes.normals, index);
        }
        // The ground, or a filled layer of the mapped geology laid on it (``colour`` its class's,
        // ``key`` what picking it opens), which is drawn as the ground is, ``after`` it in each
        // order. The ground is drawn a step behind its own depth so the lines and fills laid on
        // it stay in front; a fill is not.
        function buildGround(shape: Mesh3["geometry"], colour: Colour = o.style.relief, key = "ground", after = 0): Ground {
            const own = key === "ground" ? look : noPicture();
            const make = (pass: Uniform = {value: 0}) => material(GROUND_VERTEX, GROUND_FRAGMENT,
                {...cut, ...own, relief: {value: colour}, sun: {value: relief.sun}, alpha: {value: 1}, transparencyPass: pass});
            // The ground is drawn where nothing is beneath it at the ground opacity, opaque at full
            // opacity; below it, its depth goes first, alone, so that where a ridge hides a valley
            // only the ridge is laid over what lies behind, and it is laid over the lines beneath
            // it. Over the solids beneath it (the MARKED pixels) it is laid at the ground opacity
            // over solids times the ground opacity, so they show through it: in the see-through
            // pass while a see-through body is shown, so the two are composed in no order. A
            // hole's pixels are left to the hole.
            const open = (made: Material3) => behind(stencil(made, 0, 0, THREE.EqualStencilFunc, MARKED | HOLE), after ? 0 : 1);
            const opaque = keyed(new THREE.Mesh(shape, open(make())), key, ORDER.ground + after, LAYER.last);
            const depth = keyed(new THREE.Mesh(shape, Object.assign(open(make()), {colorWrite: false, transparent: true})), "", ORDER.groundDepth + after, LAYER.last);
            const see = keyed(new THREE.Mesh(shape, Object.assign(open(make()), {transparent: true, depthWrite: false})), key, ORDER.groundSee + after, LAYER.last);
            const overMaterial = Object.assign(stencil(make(), MARKED, 0, THREE.EqualStencilFunc, MARKED | HOLE), {transparent: true, depthWrite: false});
            const over = keyed(new THREE.Mesh(shape, overMaterial), "", ORDER.groundOver + after, LAYER.last);
            const overSee = keyed(new THREE.Mesh(shape, seeThrough(stencil(make(seePass), MARKED, 0, THREE.EqualStencilFunc, MARKED))), "", ORDER.groundOver + after, LAYER.see);
            return {opaque, over, overSee, depth, see};
        }
        // ``seeing``: whether the see-through pass is drawn, which takes the ground over the solids
        // into it.
        function placeGround(made: Ground, on: boolean, seeing: boolean) {
            const open = groundAlpha < 1;
            made.opaque.visible = on && !open;
            made.depth.visible = made.see.visible = on && open;
            made.over.visible = on && !seeing;
            made.overSee.visible = on && seeing;
            const over = (S.ground_opacity_over_solids ?? 0.4) * groundAlpha;
            for (const mesh of [made.depth, made.see]) (mesh.material as Material3).uniforms.alpha.value = groundAlpha;
            for (const mesh of [made.over, made.overSee]) (mesh.material as Material3).uniforms.alpha.value = over;
        }
        // An image's pixels are let go once three.js has copied them to the graphics card, so a
        // large image is not held decoded in the page beside its copy there. The texture is never
        // uploaded again: a lost graphics context opens the page anew.
        function uploadedOnce(texture: InstanceType<typeof THREE.Texture>, image: HTMLImageElement) {
            texture.onUpdate = () => { image.onload = image.onerror = null; image.removeAttribute("src"); };
            texture.needsUpdate = true;
            return texture;
        }
        function syncGround(seeing: boolean) {
            if (groundShown && !ground) { const shape = groundShape(); if (shape) ground = buildGround(shape); }
            if (ground) placeGround(ground, groundShown, seeing);
            for (const slot of slots) {
                if (ground && groundShown && slot.want >= 0) loadPicture(slot); else releasePicture(slot);
                slot.weight.value = slot.map.value ? slot.opacity : 0;
            }
        }

        // ------------------------------------------------------------------ shells and bodies
        // A body's material: matte Lambert under the lights above, each face lit flat by its own
        // normal (flatShading), a triangle of the surface between the model's cell centres or the
        // face of a cell, so no light smooths what was contoured; written as sRGB by its own
        // shader, then whitened toward its silhouette by its glow (in the scene style's glow
        // colour) and striped. A see-through body glows as it does solid, so a glowing body still
        // reads as one at any opacity, but an isolation's ghost (``ghost``) takes no glow, so
        // nothing set aside draws the eye; it writes the see-through pass's colours
        // (SEE_OUTPUT). Drawn as instances (a
        // volume's cells), each instance is placed by its own matrix and coloured by its own
        // colour, times ``colour``. Its corners carry the mean of their faces' normals, which a
        // halo or an outline is pushed out along so it stays closed; the light reads the faces'
        // own.
        type Look = {colour: Colour; glow: number[]; stripes: boolean; see: boolean};
        function bodyMaterial(look: Look) {
            const made = new THREE.MeshLambertMaterial({side: THREE.DoubleSide, flatShading: true});
            made.color.setRGB(toLinear(look.colour[0]), toLinear(look.colour[1]), toLinear(look.colour[2]));
            const own = {glow: {value: look.glow}, stripes: {value: look.stripes ? 1 : 0}, alpha: {value: 1}, ghost: {value: 0}, transparencyPass: look.see ? seePass : {value: 0}};
            made.userData.own = own;
            made.onBeforeCompile = shader => {
                Object.assign(shader.uniforms, {vexag: shared.vexag, up: shared.up, east: shared.east, north: shared.north}, own);
                shader.vertexShader = shader.vertexShader
                    .replace("#include <common>", "#include <common>\nuniform float vexag;varying vec3 wp;varying vec3 vn;varying vec3 vpos;varying float vd;")
                    .replace("#include <fog_vertex>", "#include <fog_vertex>\n{vec4 placed=vec4(transformed,1.);\n#ifdef USE_INSTANCING\nplaced=instanceMatrix*placed;\n#endif\nplaced=modelMatrix*placed;wp=vec3(placed.xy,placed.z/vexag);}vpos=mvPosition.xyz;vd=length(vpos);vn=transformedNormal;");
                shader.fragmentShader = shader.fragmentShader
                    .replace("#include <common>", `#include <common>
uniform vec3 glow;uniform int stripes;uniform float alpha;uniform float ghost;uniform int transparencyPass;uniform vec3 up;
varying vec3 wp;varying vec3 vn;varying vec3 vpos;varying float vd;
${SceneShading.GLSL}`)
                    .replace("#include <opaque_fragment>", `vec3 rgb=toSrgb(outgoingLight);float a=alpha;
 if(glow.x>0.&&ghost<.5){float toward=dot(normalize(vn),normalize(-vpos))*glow.z;rgb=mix(rgb,${GLOW},glow.x*pow(1.-abs(toward),2.));}
 if(stripes==1&&fract((wp.x+wp.y+wp.z)/18.)<0.35)rgb*=0.55;
 ${SEE_OUTPUT}`)
                    .replace("#include <tonemapping_fragment>", "").replace("#include <colorspace_fragment>", "");
            };
            made.customProgramCacheKey = () => `scene-body:${look.see ? 1 : 0}`;
            return look.see ? seeThrough(made) : made;
        }
        // A see-through body leaves its mark in the frame's stencil, untested by nothing but the
        // solids' depth, so the ground over it is laid as over a solid (``drawn`` sets its bits).
        const markMaterial = material(PLAIN_VERTEX, "void main(){gl_FragColor=vec4(0.);}", {}, {colorWrite: false, depthWrite: false});
        // The solids drawn again for their depth alone in the see-through pass, marking the
        // stencil as they mark the frame's (each solid's own copy, ``drawn``); the geological
        // surfaces, which take no steps, likewise.
        const depthMarked = stencil(material(PLAIN_VERTEX, "void main(){gl_FragColor=vec4(0.);}", {}, {colorWrite: false}), MARKED, MARKED);
        // A trench's channel drawn again for its depth alone, as it is drawn: from inside.
        const depthFront = material(PLAIN_VERTEX, "void main(){gl_FragColor=vec4(0.);}", {}, {colorWrite: false, side: THREE.FrontSide});
        // A surface drawn three ways, one shown at a time: solid, see-through, and its mark.
        type Drawn = {mesh: Mesh3; see: Mesh3; mark: Mesh3};
        type BodyCells = Awaited<ReturnType<typeof SceneCellBodies.read>>;
        // A body as drawn: its part inside the depth of investigation (``body``) and beyond it
        // (``beyond``, always faint), either null where it has none, its glow's halos and its
        // cells, which its pieces, crossings and top are read from whichever way it is drawn;
        // ``surfaced`` where it is drawn as its surface between the cells' centres, not as its
        // cells. ``stale`` where it holds its cells but no drawing: a body hidden when its cells
        // arrived or when the reader switched between surfaces and blocks, drawn the next time it
        // is shown, so a switch never draws a body nobody sees.
        type Built = {body: Drawn | null; beyond: Drawn | null; halos: Mesh3[]; cells: BodyCells; surfaced: boolean; own: Set<{dispose: () => void}>; stale: boolean};
        const undrawn = (cells: BodyCells): Built => ({body: null, beyond: null, halos: [], cells, surfaced: false, own: new Set(), stale: true});
        // Whether the bodies are drawn as their cells (Show bodies as blocks, under Display), not as
        // their surfaces; off when the page opens (the owner's decision of 10 December 2026).
        let asBlocks = false;
        const bodies = new Map<number, Built | "loading" | "error" | "empty">(), bodyShown = new Set<number>();
        const bodyAlpha = new Map<number, number>(), bodyGhost = new Set<number>();
        // A body's fill where the page has changed it from the one its record gives (a deposit
        // body while the reader colours the bodies by deposit model).
        const bodyColour = new Map<number, Colour>();
        // A glowing body's halo: the body pushed out by the halo's pixels, its faces turned to the
        // eye only, in the glow's colour at up to the halo's alpha of its glow, soft at its outer
        // edge (the page's HALO_FADE_GLSL).
        const HALO_FRAGMENT = `uniform vec3 glow;uniform float alpha;varying vec3 vn;varying vec3 vpos;${o.halo.glsl}
void main(){float toward=dot(normalize(vn),normalize(-vpos))*glow.z;if(toward<=0.)discard;gl_FragColor=vec4(${GLOW},clamp(alpha*glow.x*haloFade(toward),0.,1.));}`;
        // Faces of cells (SceneCellBodies) as the graphics card takes them, with their corners'
        // normals for the halo (SceneShading.cornerNormals); the light reads the faces.
        const cellShape = (s: {positions: Float64Array; faces: Uint32Array}) => geometry(local(s.positions), SceneShading.cornerNormals(s.positions, s.faces), s.faces);
        // One part of a body's surface between its cells' centres as the graphics card takes it,
        // with the piece each corner is of (``pieces``, from the record's triangle_groups), which
        // a pick and a piece's outline read: a corner is of one piece only, and the bounds tree a
        // pick builds puts the triangles in an order of its own but leaves the corners alone.
        function surfaceShape(part: SceneBodySurface) {
            const positions = o.vertices(part), faces = o.faces(part), pieces = new Int32Array(positions.length / 3).fill(-1);
            let t = 0;
            part.triangle_groups.forEach((count, k) => { for (const end = t + count; t < end; t++) for (let c = 0; c < 3; c++) pieces[faces[3 * t + c]] = k; });
            const shape = geometry(local(positions), SceneShading.cornerNormals(positions, faces), faces);
            shape.userData.pieces = pieces;
            return shape;
        }
        // The surfaces of the bodies that opened hidden, whose parts' points and triangles waited in
        // a file beside the page (SceneBody.geometry), each part whole once its file is read:
        // its arrays first, then the fields its record holds, as the pipeline wrote it.
        const filedSurfaces = new Map<number, NonNullable<SceneBody["surface"]>>();
        function filedSurface(record: SceneBody, held: SceneLayerGeometry) {
            const whole: NonNullable<SceneBody["surface"]> = {...record.surface};
            for (const part of ["inside", "beyond"] as const) {
                const arrays = held[`surface.${part}`], own = record.surface?.[part];
                if (!arrays) continue;
                if (!own) throw new Error("A body's surface file holds a part its record lacks");
                whole[part] = {...arrays, ...own};
            }
            return whole;
        }
        // What a body is drawn as: its surface between its cells' centres, the parts its record
        // carries, unless the reader asks for blocks, the record carries none (a view written
        // before 10 December 2026) or the surface decoder failed; else its cells.
        function bodyShapes(i: number, cells: BodyCells) {
            const surface = filedSurfaces.get(i) ?? S.bodies[i].surface;
            if (surface && !asBlocks && decoding)
                return {inside: surface.inside ? surfaceShape(surface.inside) : null, beyond: surface.beyond ? surfaceShape(surface.beyond) : null, surfaced: true};
            const made = SceneCellBodies.surfaces(cells);
            return {inside: made.inside ? cellShape(made.inside) : null, beyond: made.beyond ? cellShape(made.beyond) : null, surfaced: false};
        }
        // A surface solid, see-through and as its mark, in the colours of ``look``, a number of
        // ``steps`` behind the others, the solid writing the stencil's ``marks`` (its ref and write
        // mask); the solid is drawn again for the solids' depth with the steps for the
        // see-through pass (its child, so shown and hidden with it). The see-through pass needs
        // the steps: where a shell's face lies on the ground, as an inversion's shell cut at the
        // terrain does, the steps leave the ground in front, and without them the ground over
        // the solids fought the face.
        function drawn(key: string, shape: Mesh3["geometry"], look: Omit<Look, "see">, steps: number, marks: [number, number], own: Built["own"]): Drawn {
            const solid = behind(stencil(bodyMaterial({...look, see: false}), marks[0], marks[1]), steps);
            const clear = behind(stencil(bodyMaterial({...look, see: true}), MARKED, MARKED), steps);
            // The mark sets the bits its solid sets and clears none: a glowing body seen through
            // marks GLOWING, so its halo goes round it and not over it, and a body seen through
            // leaves the glowing body behind it marked, as it hides nothing.
            const mark = behind(stencil(markMaterial.clone(), marks[0], marks[0]), steps);
            const made = {mesh: keyed(new THREE.Mesh(shape, solid), key, ORDER.solid, LAYER.first),
                see: keyed(new THREE.Mesh(shape, clear), key, ORDER.solid, LAYER.see),
                mark: keyed(new THREE.Mesh(shape, mark), "", ORDER.mark)};
            const depth = behind(depthMarked.clone(), steps), ranked = new THREE.Mesh(shape, depth);
            ranked.layers.set(LAYER.ranked); made.mesh.add(ranked);
            for (const item of [solid, clear, depth, mark]) own.add(item);
            own.add(shape);
            return made;
        }
        // A body's two parts are both keyed as the body, so either opens its details; the part
        // beyond the depth of investigation is ranked behind every body (two ground ranks less
        // its body's rank), so a solid wins where they meet.
        function installBody(i: number, cells: BodyCells) {
            const bd = S.bodies[i], box = SceneCellBodies.bounds(cells);
            if (!bodyShown.has(i)) { bodies.set(i, undrawn(cells)); o.installed(i, box, cells); return; }
            const made = bodyShapes(i, cells);
            if (!made.inside && !made.beyond) { bodies.set(i, "empty"); o.installed(i, box, cells); return; }
            const glow = made.inside ? o.glow(i) : 0, own: Built["own"] = new Set(), colour = bodyColour.get(i) ?? bd.colour, stripes = bd.pattern === "stripes";
            const inside = made.inside;
            const body = inside ? drawn(`body:${i}`, inside, {colour, glow: [glow, 0, 1], stripes}, o.rank.body(i), glow > 0 ? [MARKED | GLOWING, MARKED | GLOWING] : [MARKED, MARKED | GLOWING], own) : null;
            const halos: Mesh3[] = [];
            if (inside && glow > 0) {
                const halo = (alpha: number) => ({glow: {value: [glow, 1, 1]}, inflate: {value: o.halo.px}, alpha: {value: alpha}});
                const mask = stencil(material(INFLATED_VERTEX, HALO_FRAGMENT, halo(1), {colorWrite: false, depthWrite: false}), HALO, HALO);
                const lit = stencil(material(INFLATED_VERTEX, HALO_FRAGMENT, halo(o.halo.alpha), {depthTest: false, depthWrite: false, transparent: true, blending: THREE.AdditiveBlending}),
                    HALO, 0, THREE.EqualStencilFunc, HALO | GLOWING);
                halos.push(keyed(new THREE.Mesh(inside, mask), "", ORDER.haloMask), keyed(new THREE.Mesh(inside, lit), "", ORDER.haloGlow, LAYER.last));
                own.add(mask); own.add(lit);
            }
            const beyond = made.beyond ? drawn(`body:${i}`, made.beyond, {colour, glow: [0, 0, 1], stripes}, o.rank.beyond(i), [MARKED, MARKED | GLOWING], own) : null;
            bodies.set(i, {body, beyond, halos, cells, surfaced: made.surfaced, own, stale: false});
            o.installed(i, box, cells);
        }
        // A body's drawing taken out of the scene and let go of, its pick structure with its
        // geometry; its cells stay with the caller.
        function dropBody(built: Built) {
            for (const made of [built.body, built.beyond]) if (made) for (const mesh of [made.mesh, made.see, made.mark]) root.remove(mesh);
            for (const halo of built.halos) root.remove(halo);
            for (const item of built.own) { seeMaterials.delete(item as Lambert3); item.dispose(); }
        }
        // Every body shown drawn again as its cells (``on``) or as its surface, from the cells it
        // already holds, and the open feature's outline made again of the new drawing. A body
        // hidden lets its drawing go and is drawn the new way when it is next shown (syncBodies).
        function drawAsBlocks(on: boolean) {
            if (on === asBlocks) return;
            asBlocks = on;
            for (const [i, built] of bodies) {
                if (typeof built !== "object" || built.stale) continue;
                dropBody(built);
                installBody(i, built.cells);
            }
            selection.again(); hovering.again();
        }
        // The outlines made again where they go round body ``i`` or one of its pieces, once it
        // has been drawn anew.
        function outlinesAgain(i: number) {
            for (const outlines of [selection, hovering]) {
                const key = outlines.outlined(), match = key ? /^(?:body|piece):(\d+)(?::|$)/.exec(key) : null;
                if (match && +match[1] === i) outlines.again();
            }
        }
        // Whether a see-through body is shown this frame.
        let seeing = false;
        function syncBodies() {
            seeing = false;
            S.bodies.forEach((bd, i) => {
                const on = bodyShown.has(i);
                if (on && !bodies.has(i)) {
                    if (!bd.cell_mask) bodies.set(i, "empty");
                    else {
                        bodies.set(i, "loading"); loading++;
                        // A body with a surface waits for the surface decoder too; one the decoder
                        // fails is drawn as its cells (bodyShapes).
                        const decoder = bd.surface ? o.decoderReady.catch(() => undefined) : null;
                        // One that opened hidden reads its surface's file too, verified, once.
                        const filed = bd.geometry && !filedSurfaces.has(i) ? SceneAssets.load<SceneLayerGeometry>(bd.geometry) : null;
                        Promise.all([SceneCellBodies.read(bd.cell_mask), decoder, filed]).then(([cells, , held]) => {
                            if (bodies.get(i) !== "loading") return;
                            if (held) filedSurfaces.set(i, filedSurface(bd, held));
                            installBody(i, cells);
                        })
                            .catch(() => { if (bodies.get(i) === "loading") bodies.set(i, "error"); }).finally(() => { loading--; changedSoon(); });
                    }
                }
                let built = bodies.get(i);
                if (on && typeof built === "object" && built.stale) { installBody(i, built.cells); outlinesAgain(i); built = bodies.get(i); }
                if (typeof built !== "object") return;
                // A model's ensemble layer is drawn faint, so the shell itself reads first; the
                // cells beyond the depth of investigation fainter still, whatever the slider.
                const alpha = (bodyAlpha.get(i) ?? 1) * (bd.certainty ? FAINT.ensemble : 1), ghost = bodyGhost.has(i);
                const place = (made: Drawn | null, a: number) => {
                    if (!made) return;
                    const solid = a >= 1;
                    made.mesh.visible = on && solid; made.see.visible = made.mark.visible = on && !solid;
                    const own = (made.see.material as Lambert3).userData.own as {alpha: Uniform; ghost: Uniform};
                    own.alpha.value = a; own.ghost.value = ghost ? 1 : 0;
                    if (on && !solid) seeing = true;
                };
                place(built.body, alpha); place(built.beyond, alpha * FAINT.beyond);
                for (const halo of built.halos) halo.visible = on && !ghost;
            });
        }
        // The pieces of one body (SceneCellBodies.pieces), worked out the first time one of its
        // pieces is asked for and kept until another body's are: a licence's shells hold millions
        // of cells between them.
        let pieceCache: {body: number; found: ReturnType<typeof SceneCellBodies.pieces>} | null = null;
        function piecesOf(i: number) {
            const built = bodies.get(i);
            if (typeof built !== "object") return null;
            if (pieceCache?.body !== i) pieceCache = {body: i, found: SceneCellBodies.pieces(built.cells)};
            return pieceCache.found;
        }
        /** The piece of body ``i`` at or nearest ``point`` (absolute, in true metres), or null. */
        function pieceAt(i: number, point: ArrayLike<number>) {
            const built = bodies.get(i), found = piecesOf(i);
            if (typeof built !== "object" || !found) return null;
            const cell = SceneCellBodies.cellAt(built.cells, point);
            return cell === null || found.labels[cell] < 0 ? null : found.labels[cell];
        }
        // ------------------------------------------------------------------ lines (SceneLines)
        // Every line the view draws is a set of SceneLines: its casing and its core, one mesh each
        // over one geometry, drawn in that order.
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
                mesh.frustumCulled = false;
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
        const showLines = (set: LineSet | null, on: boolean) => { if (set) for (const mesh of set.meshes) mesh.visible = on; };
        // A line on the ground lies on the ground's own triangles (the page's onGround), LINE_LIFT_M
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
        // drawn as a line of one width on the screen (SceneLines), ``minimumPx`` wide with its
        // casing however near or far it is, so a hole never hides the body it crosses. A proposed
        // hole's line and sleeves are cased ``casingPx`` wide on each side in the trace's dark rim
        // colour; every other line carries a rim of RIM_PX in that colour inside its least width.
        const RIM_PX = 0.75;
        /** A drill symbol drawn: its meshes, in the order drawn, how wide it is drawn and how
            many stretches of line it is drawn in, and how to let them go. Each mesh is ordered as
            a hole's (ORDER.holes, its line's core a step after its casing), so a layer drawn
            elsewhere moves every one of them by the same step. */
        type DrillDrawn = {meshes: Mesh3[]; colour: Colour; width: number; casing: number; stretches: number; drop: () => void};
        function drillLine(paths: Vec3[][], colour: Colour, minimumPx: number, casingPx: number, settings: Partial<Material3>, mark: (made: Material3) => void): DrillDrawn {
            const weight = casingPx > 0 ? {width: minimumPx, casing: casingPx} : {width: Math.max(1, minimumPx - 2 * RIM_PX), casing: RIM_PX};
            const line = lineSet(paths.map(path => path.map(p => [p[0], p[1], p[2]])), {colour, weight, casing: ds.trace_halo_color, pull: 0}, "", ORDER.holes, [], true, settings);
            for (const made of line?.own ?? []) mark(made);
            return {meshes: line?.meshes ?? [], colour, width: minimumPx, casing: casingPx, stretches: (line?.shape.index?.count ?? 0) / 6, drop: () => dropLines(line)};
        }
        // A drill symbol as the page's builders describe it (DrillMesh): a trace or a log's
        // sleeve along its paths, a track's ribbon, or a point log's marker; null where it has no
        // triangle.
        function drillSymbol(m: DrillMesh, settings: Partial<Material3> = {}, mark: (made: Material3) => void = () => {}): DrillDrawn | null {
            if (m.paths) {
                const drawn = drillLine(m.paths, m.colour, m.minimum_px ?? ds.trace_minimum_px, 0, settings, mark);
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
            return {meshes: [mesh], colour: m.colour, width: 0, casing: 0, stretches: 0, drop: () => { root.remove(mesh); mesh.geometry.dispose(); look!.dispose(); }};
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
            pieces.push(drillLine([hole.path], colour, minimum, casing, {}, holeMark));
            if (proposed) for (const zone of p?.intervals || []) {
                if (zone.kind !== "target zone" && zone.kind !== "deposit body") continue;
                const piece = SceneDrillLogs.along(hole.path, zone.from_m, zone.to_m);
                if (piece) pieces.push(drillLine([piece], colour, ds.trace_minimum_px + 4, casing, {}, holeMark));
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
            logMeshes.forEach(drawn => { for (const mesh of drawn?.meshes ?? []) mesh.visible = logsShown; });
        }
        // A hole's stretch inside a deposit body shown is drawn through the body's surface, since
        // the stretch lies inside it and the body is solid unless the reader lowers its opacity:
        // untested for depth, only where a body or a hole is drawn (MARKED or HOLE, which a
        // see-through body marks too), so it shows where its body shows (through the see-through
        // ground as the body does) and not where the opaque ground covers it. It is drawn after
        // everything but the mark round the open feature, and its dark rim sets it apart from its
        // body's glow.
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
                for (const mesh of crossingMeshes.get(k)?.meshes ?? []) mesh.visible = on;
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
        const TEXTURED_FRAGMENT = `uniform sampler2D map;uniform float alpha;uniform int lit;uniform int transparencyPass;varying vec2 vuv;varying vec3 vn;${SceneShading.PLAIN_GLSL}
void main(){vec4 c=texture2D(map,vuv);if(c.a>0.)c.rgb/=c.a;float a=clamp(alpha*c.a,0.,1.);if(a<=0.)discard;vec3 rgb=c.rgb;
 if(lit==1)rgb*=plainLight(vn);${SEE_OUTPUT}}`;
        // A trench's channel is opaque and drawn from inside alone, its faces wound to face into
        // the channel: seen through the see-through ground its near wall would otherwise cover the
        // cut it bounds. It marks nothing, since the ground is cut open over it, and is drawn after
        // the halos' marks, so only a solid hides a halo.
        const TRENCH_ORDER = ORDER.haloMask + 0.5;
        type Textured = {meshes: Mesh3[]; shape: Mesh3["geometry"]; own: {map: Uniform}; texture: InstanceType<typeof THREE.Texture> | null; kind: string; wanted: string | null; failed: string | null; trench: boolean; marker: number; frame: LineSet | null; marks: LineSet[]};
        const texturedLayers = new Map<number, Textured | "loading" | "error">(), texturedShown = new Set<number>();
        // An IP section's frame: its top along the ground, its foot and both its ends, ticked
        // every ``tick_m`` metres down each end (ticks DEPTH_TICK_PX long across the end), light
        // with a dark casing; heavier while its line is under the pointer.
        const CURTAIN_FRAME = {width: 1, casing: 0.75}, CURTAIN_FRAME_LIT = {width: 2.5, casing: 1}, CURTAIN_COLOUR: Colour = [0.9, 0.92, 0.94], DEPTH_TICK_PX = 8;
        function curtainFrame(frame: NonNullable<SceneTextured["frame"]>) {
            const top = frame.top, foot = top.map((p, k) => [p[0], p[1], frame.foot ? frame.foot[k] : p[2] - (frame.depth_m ?? 0)]);
            if (top.length < 2) return null;
            const ends = [[top[0], foot[0]], [top[top.length - 1], foot[foot.length - 1]]];
            const marks: NonNullable<Parameters<typeof SceneLines.geometry>[1]> = [];
            for (const [high, low] of ends) for (let d = frame.tick_m; d < high[2] - low[2] - 1e-6; d += frame.tick_m)
                marks.push({at: [high[0], high[1], high[2] - d], toward: [high[0], high[1], high[2] - d - 1], kind: "tick", length: DEPTH_TICK_PX});
            return lineSet([top, foot, ...ends], {colour: CURTAIN_COLOUR, weight: CURTAIN_FRAME, pull: 1}, "", ORDER.lines, marks);
        }
        // The lines the IP package draws on a section, as thin as it draws them: its depth of
        // investigation solid and its chargeable contour dashed, each black over a light casing,
        // as the package draws its depth of investigation over a white one, so both read on the
        // darkest colours of the palettes. Each lies on its section, pulled toward the eye as
        // the section's frame is.
        const SECTION_DOI = {width: 1.5, casing: 0.75}, SECTION_CONTOUR = {width: 1.25, casing: 0.5};
        function sectionMarks(record: SceneTextured) {
            const sets = [
                lineSet(record.doi_paths ?? [], {colour: o.style.doi_line, weight: SECTION_DOI, pull: 1}, "", ORDER.lines),
                lineSet(record.threshold_paths ?? [], {colour: o.style.doi_line, weight: SECTION_CONTOUR, dashed: true, pull: 1}, "", ORDER.lines),
            ];
            return sets.filter((set): set is LineSet => !!set);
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
            texturedLayers.set(i, {meshes, shape, own, texture: null, kind: "", wanted: null, failed: null, trench, marker, frame: record.frame ? curtainFrame(record.frame) : null, marks: sectionMarks(record)});
        }
        // A layer's image is drawn pixel by pixel, as the view draws model cells (its drawing
        // standard): wherever one of its pixels, a pixel of a section's 2.5 m display grid as the
        // IP package draws it or a sample's colour, covers more than a pixel of the screen it is
        // a block of its own colour, never blended with its neighbours (magnified by its nearest
        // pixel), so the view draws no value between them that the package does not draw. Far
        // off, where one pixel of the screen covers several of the image's and they cannot be
        // told apart, it is read between mipmap levels each the average of the level above, so a
        // licence-wide view does not pick one pixel in many for each screen pixel, which draws
        // the sections as flickering stripes. The image's colours are stored times their
        // opacity, so a clear pixel (ground holding no model) adds no colour to those it is
        // averaged with. A class picture is read by its nearest pixel throughout, so its classes
        // never blend, and a colour strip the sample markers or a trench's zones index, one pixel
        // high, pixel by pixel alone.
        function texturedTexture(record: SceneTextured, image: HTMLImageElement) {
            const texture = new THREE.Texture(image), strip = image.naturalHeight <= 1, classes = !!record.legend?.classes;
            texture.flipY = false; texture.premultiplyAlpha = true;
            texture.magFilter = THREE.NearestFilter;
            texture.minFilter = strip || classes ? THREE.NearestFilter : THREE.LinearMipmapLinearFilter;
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
                for (const set of built.marks) showLines(set, drawn);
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
        let cutKey = "|", rims: LineSet[] = [];
        const trenchShown = (built: Textured | "loading" | "error" | undefined, i: number): built is Textured => typeof built === "object" && built.trench && texturedShown.has(i);
        function syncCut() {
            const drawn: number[] = [];
            texturedLayers.forEach((built, i) => { if (trenchShown(built, i)) drawn.push(i); });
            const key = `${drawn.sort((a, b) => a - b).join(",")}|${T.key?.() ?? ""}`;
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
        // its weight (SceneLines.weightOf), left out where the ground or a body hides it; the
        // sub-areas' outlines dashed. An IP line also carries a tick at each of its stations and an arrow at its end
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
                const set = lineSet(group.paths, {colour: colours.get(cls) || o.style.outline_fallback, weight, dashed}, `overlay:${oi}`, ORDER.lines, group.marks);
                if (set) sets.push(set);
            });
            overlayRings.set(oi, rings);
            overlays.set(oi, {sets, weight});
        }
        // A filled layer of the mapped geology (``fill``): each closed ring laid on the ground in
        // its class's colour, shaded by the relief and cut open as the ground is and at the
        // ground's opacity, its edge a thin line. A ring is cut into triangles (three.js's
        // ShapeUtils, its holes left open), and each triangle is cut by the drawn ground's own
        // triangles (groundShape), so every piece lies in one of them, LINE_LIFT_M above it:
        // the fill follows every bend of the ground the page draws, as a line on it does, and
        // nothing between the terrain's nodes is made up. Each corner takes the height and the
        // relief's normal the ground has there. The pieces remember their rings, so a pick inside
        // one opens its ring's details (``overlay:<layer>:<ring>``). Without terrain the ring's
        // triangles lie on the ground as the page gives it.
        function clipConvex(subject: number[][], clip: number[][]) {
            let out = subject;
            for (let k = 0; k < clip.length && out.length; k++) {
                const a = clip[k], b = clip[(k + 1) % clip.length], input = out;
                const side = (p: number[]) => (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]);
                out = [];
                for (let i = 0; i < input.length; i++) {
                    const p = input[i], q = input[(i + 1) % input.length], sp = side(p), sq = side(q);
                    if (sp >= 0) out.push(p);
                    if (sp >= 0 !== sq >= 0) { const t = sp / (sp - sq); out.push([p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t]); }
                }
            }
            return out;
        }
        function fillShape(rings: {ring: OverlayRing; index: number}[]) {
            const positions: number[] = [], normals: number[] = [], owners: number[] = [];
            const nodes = G ? G.nodes() : null, nx = G?.nx ?? 0, ny = G?.ny ?? 0;
            const gx = nodes ? Array.from({length: nx}, (_, c) => nodes.positions[3 * c]) : [], gy = nodes ? Array.from({length: ny}, (_, r) => nodes.positions[3 * r * nx + 1]) : [];
            // The column or row of nodes at or before ``v``, within the grid.
            const cellOf = (grid: number[], v: number) => { let lo = 0, hi = grid.length - 2; while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (grid[mid] <= v) lo = mid; else hi = mid - 1; } return Math.max(0, lo); };
            // A corner in cell (i, j)'s triangle ``upper`` (its north-west half): its height on
            // the drawn ground and the relief's normal there, both read between the triangle's
            // three nodes.
            const corner = (p: number[], i: number, j: number, upper: boolean) => {
                const tx = (p[0] - gx[i]) / (gx[i + 1] - gx[i]), ty = (p[1] - gy[j]) / (gy[j + 1] - gy[j]);
                const sw = j * nx + i, corners = [sw, sw + 1, sw + nx, sw + nx + 1], weights = groundTriangle(tx, ty, upper);
                let z = 0; const n = [0, 0, 0];
                for (let q = 0; q < 4; q++) {
                    const node = corners[q], w = weights[q];
                    if (!w) continue;
                    z += w * nodes!.positions[3 * node + 2]; for (let k = 0; k < 3; k++) n[k] += w * nodes!.normals[3 * node + k];
                }
                const length = Math.hypot(n[0], n[1], n[2]) || 1;
                positions.push(p[0], p[1], z + LINE_LIFT_M); normals.push(n[0] / length, n[1] / length, n[2] / length);
            };
            const flat = (pts: number[][]) => {
                const out = pts.map(p => new THREE.Vector2(p[0], p[1]));
                if (out.length > 1 && out[0].equals(out[out.length - 1])) out.pop();
                return out;
            };
            for (const {ring, index} of rings) {
                const outer = flat(ring.pts), holes = (ring.holes ?? []).map(flat).filter(hole => hole.length >= 3);
                if (outer.length < 3) continue;
                const corners = [outer, ...holes].flat();
                for (const [a, b, c] of THREE.ShapeUtils.triangulateShape(outer, holes)) {
                    const triangle = [corners[a], corners[b], corners[c]].map(v => [v.x, v.y]);
                    if (!nodes) {
                        for (const p of triangle) { positions.push(p[0], p[1], o.drape([p], LINE_LIFT_M)[0][2]); normals.push(0, 0, 1); }
                        owners.push(index);
                        continue;
                    }
                    const xs = triangle.map(p => p[0]), ys = triangle.map(p => p[1]);
                    const i0 = cellOf(gx, Math.min(...xs)), i1 = cellOf(gx, Math.max(...xs)), j0 = cellOf(gy, Math.min(...ys)), j1 = cellOf(gy, Math.max(...ys));
                    for (let j = j0; j <= j1; j++) for (let i = i0; i <= i1; i++) {
                        if (!G!.supported[j * (nx - 1) + i]) continue;
                        const sw = [gx[i], gy[j]], se = [gx[i + 1], gy[j]], nw = [gx[i], gy[j + 1]], ne = [gx[i + 1], gy[j + 1]];
                        for (const [half, upper] of [[[sw, se, ne], false], [[sw, ne, nw], true]] as [number[][], boolean][]) {
                            const piece = clipConvex(triangle, half);
                            // A piece is convex: a fan from its first corner.
                            for (let k = 1; k + 1 < piece.length; k++) {
                                for (const p of [piece[0], piece[k], piece[k + 1]]) corner(p, i, j, upper);
                                owners.push(index);
                            }
                        }
                    }
                }
            }
            if (!owners.length) return null;
            const shape = geometry(local(positions), normals);
            shape.userData.rings = Int32Array.from(owners);
            return shape;
        }
        type BuiltFill = {made: Ground; shape: Mesh3["geometry"]};
        const fills = new Map<number, BuiltFill[]>();
        function installFill(oi: number, rings: OverlayRing[]) {
            const ov = S.overlays![oi], colours = new Map(ov.classes.map(c => [c.key, c.colour] as const)), byClass = new Map<string, {ring: OverlayRing; index: number}[]>();
            rings.forEach((ring, index) => { const group = byClass.get(ring.cls ?? "") ?? []; group.push({ring, index}); byClass.set(ring.cls ?? "", group); });
            const built: BuiltFill[] = [];
            byClass.forEach((members, cls) => {
                const shape = fillShape(members);
                if (!shape) return;
                const made = buildGround(shape, colours.get(cls) || o.style.outline_fallback, `fill:${oi}`, 0.01);
                for (const mesh of [made.opaque, made.see]) mesh.userData.rings = shape.userData.rings;
                built.push({made, shape});
            });
            fills.set(oi, built);
        }
        // What picking a surface opens: a fill's ring under the pointer (``overlay:<layer>:<ring>``)
        // or the surface's own key.
        function keyOfHit(hit: {object: {userData: Record<string, unknown>}; faceIndex?: number | null | undefined}) {
            const key = hit.object.userData.key as string, fill = /^fill:(\d+)$/.exec(key);
            if (!fill) return key;
            const ring = (hit.object.userData.rings as Int32Array | undefined)?.[hit.faceIndex ?? -1];
            return ring === undefined ? "" : `overlay:${fill[1]}:${ring}`;
        }
        // The outline under the pointer (``overlay:<layer>:<ring>``), drawn again over itself two
        // pixels wider in its colour, and the curtains it names (``highlight``).
        let highlighted: string | null = null, highlightSet: LineSet | null = null, highlightedLine: string | null = null;
        function syncOverlays(seeing: boolean) {
            (S.overlays || []).forEach((ov, oi) => {
                const on = overlayShown.has(oi);
                if (on && !overlays.has(oi)) {
                    const install = (rings: OverlayRing[]) => { installOverlay(oi, rings); if (ov.fill) installFill(oi, rings); };
                    if (Array.isArray(ov.rings)) install(ov.rings);
                    else {
                        overlays.set(oi, "loading"); loading++;
                        SceneAssets.load<OverlayRing[]>(ov.rings).then(install).catch(() => overlays.set(oi, "error")).finally(() => { loading--; o.changed(); });
                    }
                }
                const built = overlays.get(oi);
                if (typeof built === "object") for (const set of built.sets) showLines(set, on);
                for (const fill of fills.get(oi) ?? []) placeGround(fill.made, on, seeing);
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
        const boundary = lineSet((S.boundary || []).map(ring => draped(ring)), {colour: o.style.boundary, weight: SceneLines.WEIGHTS.boundary}, "boundary", ORDER.lines);
        let boundaryShown = true;

        // ------------------------------------------------------------------ geological surfaces
        // A geological model unit's surface (GemPy), drawn solid in its colour and lit as the
        // solids are, by a material of its own with no glow, stripes or dots. A ghost of one,
        // while another layer is isolated, is drawn see-through. Each is read the first time it
        // is shown.
        function surfaceMaterial(colour: Colour, see: boolean) {
            const made = new THREE.MeshLambertMaterial({side: THREE.DoubleSide});
            made.color.setRGB(toLinear(colour[0]), toLinear(colour[1]), toLinear(colour[2]));
            const own = {alpha: {value: 1}, transparencyPass: see ? seePass : {value: 0}};
            made.userData.own = own;
            made.onBeforeCompile = shader => {
                Object.assign(shader.uniforms, own);
                shader.fragmentShader = shader.fragmentShader
                    .replace("#include <common>", `#include <common>\nuniform float alpha;uniform int transparencyPass;\n${SceneShading.GLSL}`)
                    .replace("#include <opaque_fragment>", `vec3 rgb=toSrgb(outgoingLight);float a=alpha;${SEE_OUTPUT}`)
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
                mark: keyed(new THREE.Mesh(shape, stencil(markMaterial.clone(), MARKED, MARKED)), "", ORDER.mark),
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
        // The ground grid with its RL post, the floor with the box's upright edges and the bodies'
        // depth-to-top droppers, in the page's colours and opacities (scene_page
        // FRAME_LINES), as hairlines (SceneLines.WEIGHTS.frame) after the ground and before the
        // see-through ground. Each is given as pairs of points.
        function frameLines(points: ArrayLike<number>, lines: FrameLook) {
            const pairs: number[][][] = [];
            for (let k = 0; k + 5 < points.length; k += 6) pairs.push([[points[k], points[k + 1], points[k + 2]], [points[k + 3], points[k + 4], points[k + 5]]]);
            return lineSet(pairs, {colour: lines.colour, alpha: lines.alpha, weight: SceneLines.WEIGHTS.frame}, "", ORDER.lines);
        }
        const F = o.lines;
        const framing = {grid: F.grid && frameLines(F.grid.points, F.grid), floor: F.floor && frameLines(F.floor.points, F.floor)};
        const framingShown = new Set<string>();
        // The droppers the page asks for (``droppers``), made again when they change: which
        // bodies are shown, and which of them the page drops from, changes them.
        let dropperKey = "", dropperPoints: ArrayLike<number> = [], droppers: LineSet | null = null;
        function syncFraming() {
            for (const [name, lines] of Object.entries(framing)) showLines(lines, framingShown.has(name));
            const key = Array.from(dropperPoints).join(",");
            if (key === dropperKey) return;
            dropperKey = key;
            dropLines(droppers);
            droppers = dropperPoints.length ? frameLines(dropperPoints, F.droppers) : null;
        }

        // ------------------------------------------------------------------ the sketched holes
        // Where a straight line lies inside each body shown, read from its cells
        // (SceneCellBodies.crossings): the hole sketch's preview (SceneSketch). Each stretch of
        // the whole line beyond its start is given, in its parts within and beyond the depth of
        // investigation. A body shown whose cells are still arriving is pending.
        function cross(start: Vec3, along: Vec3) {
            syncBodies();
            const hits: SceneLineHit[] = [], pending: string[] = [], length = Math.hypot(...along) || 1;
            const unit = along.map(v => v / length);
            bodyShown.forEach(i => {
                const built = bodies.get(i);
                if (typeof built !== "object") { if (built !== "empty" && built !== "error") pending.push(`body:${i}`); return; }
                const stretches = SceneCellBodies.crossings(built.cells, start, unit);
                if (stretches.length) hits.push({key: `body:${i}`, body: i, stretches});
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
                const minimum = ds.trace_minimum_px + (d.current ? 2 : 0);
                add(drillLine([d.path], ds.trace_halo_color, minimum, ds.proposed_casing_px, {}, holeMark), ORDER.holes);
                if (d.dashes.length) add(drillLine(d.dashes, ds.planned_color, minimum, 0, {}, holeMark), ORDER.holes + 0.1);
                if (d.sleeves.length) add(drillLine(d.sleeves, ds.planned_color, ds.trace_minimum_px + 4, ds.proposed_casing_px,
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
            else if (kind === "hole") set(holeShown);
            else if (kind === "textured") set(texturedShown);
            else if (kind === "crossing") set(crossingShown);
            else if (key === "logs") logsShown = on;
            else if (kind === "overlay") set(overlayShown);
            else if (kind === "boundary") boundaryShown = on;
            else if (key === "ground") groundShown = on;
            else if (kind === "picture" && PICTURES[index]) {
                const slot = slots[slotOf(index)];
                if (on) slot.want = index;
                else if (slot.want === index) { slot.want = -1; slot.failed = false; }
            }
            else if (kind === "geology") set(geologyShown);
            else if (key === "grid" || key === "floor") { if (on) framingShown.add(key); else framingShown.delete(key); }
            else if (key === "blocks") drawAsBlocks(on);
            // A layer whose geometry could not be loaded is loaded again when it is next shown.
            if (!on && kind === "body" && bodies.get(index) === "error") bodies.delete(index);
            if (!on && kind === "textured" && texturedLayers.get(index) === "error") texturedLayers.delete(index);
        }
        function state(key: string): GeometryState {
            const [kind, first] = key.split(":");
            // ``picture`` alone is the picture of the ground's slot, whichever picture it holds.
            if (key === "picture") return pictureState(slots[0]);
            if (kind === "picture") { const slot = PICTURES[+first] ? slots[slotOf(+first)] : undefined; return slot && slot.want === +first ? pictureState(slot) : "idle"; }
            const built = kind === "body" ? bodies.get(+first) : kind === "textured" ? texturedLayers.get(+first) : undefined;
            // A textured layer written into the page and shown waits for the surface decoder
            // (readable).
            const waiting = !decoding && kind === "textured" && texturedShown.has(+first);
            return built === undefined ? (waiting ? "loading" : "idle") : built === "loading" || built === "error" ? built : "ready";
        }
        // A body or a geological surface below full opacity is drawn see-through (an isolation's
        // ghost among them, ``ghost`` true, which takes no glow); the ground below full opacity
        // is laid see-through over what lies beneath it.
        function opacity(key: string, alpha: number, ghost = false) {
            const match = /^(body|geology):(\d+)$/.exec(key), picture = /^picture:(\d+)$/.exec(key);
            if (key === "ground") groundAlpha = alpha;
            if (picture && PICTURES[+picture[1]]) slots[slotOf(+picture[1])].opacity = alpha;
            if (!match) return;
            (match[1] === "body" ? bodyAlpha : geologyAlpha).set(+match[2], alpha);
            if (match[1] === "body" && ghost) bodyGhost.add(+match[2]);
            else if (match[1] === "body") bodyGhost.delete(+match[2]);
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
            for (const made of [built.body, built.beyond]) if (made) for (const mesh of [made.mesh, made.see]) (mesh.material as Lambert3).color.setRGB(toLinear(rgb[0]), toLinear(rgb[1]), toLinear(rgb[2]));
        }

        // ------------------------------------------------------------------ the outline
        // The feature whose details are open is outlined by its own surface three times more: once
        // to mark its silhouette in the stencil (its own bit), untested for depth, then pushed out
        // by the rim's and the line's pixels together, in the line's colour, and last by the
        // rim's alone, in the rim's, both drawn only outside that silhouette. So the mark goes
        // round the whole feature wherever the ground or another body hides part of it. The body
        // under the pointer is outlined the same way, more lightly, before it (``hovering``).
        type Outlined = {shown: () => boolean; twins: Mesh3[]; own: Mesh3["geometry"] | null};
        function outliner(bit: number, linePx: number, rimPx: number, orders: [number, number, number]) {
            const mask = stencil(material(PLAIN_VERTEX, "void main(){gl_FragColor=vec4(0.);}", {}, {colorWrite: false, depthTest: false, depthWrite: false, transparent: true}), bit, bit);
            const lineInflate = {value: rimPx + linePx}, rimInflate = {value: rimPx};
            const outside = (colour: number[], inflate: Uniform) => stencil(material(INFLATED_VERTEX, "uniform vec3 colour;void main(){gl_FragColor=vec4(colour,1.);}", {colour: {value: colour}, inflate},
                {depthTest: false, depthWrite: false, transparent: true}), bit, 0, THREE.NotEqualStencilFunc, bit);
            const line = outside(o.style.selection_line, lineInflate), rim = outside(o.style.selection_rim, rimInflate);
            // ``shown``: whether what is outlined is drawn this frame, solid or see-through.
            let outlined: string | null = null, meshes: Outlined[] = [];
            function by(shown: () => boolean, shape: Mesh3["geometry"], own: boolean) {
                const index = shape.index;
                // Pushed out of a closed surface, whichever way its faces turn.
                const out = index ? SceneShading.outwardSign(shape.attributes.position.array, index.array) : 1;
                lineInflate.value = (rimPx + linePx) * out; rimInflate.value = rimPx * out;
                meshes.push({shown, own: own ? shape : null,
                    twins: [keyed(new THREE.Mesh(shape, mask), "", orders[0], LAYER.last), keyed(new THREE.Mesh(shape, line), "", orders[1], LAYER.last),
                        keyed(new THREE.Mesh(shape, rim), "", orders[2], LAYER.last)]});
            }
            function outline(key: string | null) {
                if (key === outlined) return;
                for (const {twins, own} of meshes) { for (const twin of twins) root.remove(twin); own?.dispose(); }
                meshes = []; outlined = key;
                if (!key) return;
                if (key.startsWith("piece:")) { const piece = pieceShape(key); if (piece) by(piece.shown, piece.shape, true); return; }
                const match = /^body:(\d+)$/.exec(key), built = match ? bodies.get(+match[1]) : undefined;
                if (typeof built !== "object") return;
                for (const made of [built.body, built.beyond]) if (made) by(drawnNow(made), made.mesh.geometry, false);
            }
            return {outline, outlined: () => outlined, meshes: () => meshes,
                // Made again of a body's new drawing.
                again: () => { const open = outlined; outline(null); outline(open); }};
        }
        const drawnNow = (made: Drawn | null) => () => !!made && (made.mesh.visible || made.see.visible);
        // One piece of a body (piece:<body>:<piece>) as the body is drawn: the triangles of its
        // surface of that piece, both parts together (surfaceShape), or the outer faces of its
        // cells alone, made apart from the body's own buffers, so they can be let go of when the
        // outline moves; null where the body has no such piece.
        function pieceShape(key: string) {
            const match = /^piece:(\d+):(\d+)$/.exec(key), built = match ? bodies.get(+match[1]) : undefined, found = match ? piecesOf(+match[1]) : null;
            const k = match ? +match[2] : -1;
            if (typeof built !== "object" || built.stale || !found || !(k < found.counts.length)) return null;
            const shown = () => drawnNow(built.body)() || drawnNow(built.beyond)();
            if (built.surfaced) { const shape = surfacePiece([built.body, built.beyond], k); return shape && {shown, shape}; }
            const faces = SceneCellBodies.pieceSurface(built.cells, found.labels, k);
            if (!faces) return null;
            return {shown, shape: cellShape(faces)};
        }
        // The triangles of piece ``k`` of a body drawn as its surface, from each of its parts, with
        // their corners' positions and normals copied: a shape sharing the body's buffers would
        // let them go with it.
        function surfacePiece(parts: (Drawn | null)[], k: number) {
            const positions: number[] = [], normals: number[] = [], faces: number[] = [];
            for (const made of parts) {
                if (!made) continue;
                const shape = made.mesh.geometry, pieces = shape.userData.pieces as Int32Array, index = shape.index!.array;
                const at = shape.attributes.position.array, normal = shape.attributes.normal.array, renumbered = new Map<number, number>();
                for (let t = 0; t < index.length; t += 3) {
                    if (pieces[index[t]] !== k) continue;
                    for (let c = 0; c < 3; c++) {
                        const v = index[t + c];
                        let n = renumbered.get(v);
                        if (n === undefined) {
                            n = positions.length / 3; renumbered.set(v, n);
                            positions.push(at[3 * v], at[3 * v + 1], at[3 * v + 2]); normals.push(normal[3 * v], normal[3 * v + 1], normal[3 * v + 2]);
                        }
                        faces.push(n);
                    }
                }
            }
            return faces.length ? geometry(new Float32Array(positions), normals, faces) : null;
        }
        const selection = outliner(SELECTED, OUTLINE_PX, OUTLINE_RIM_PX, [ORDER.selectedMask, ORDER.selectedLine, ORDER.selectedRim]);
        const hovering = outliner(HOVERED, HOVER_PX, HOVER_RIM_PX, [ORDER.hoveredMask, ORDER.hoveredLine, ORDER.hoveredRim]);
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
            // The key light turns with the camera: its direction in view space is
            // SceneShading.KEY_LIGHT, so in the world it is that direction turned back by the view's rotation.
            const k = SceneShading.KEY_LIGHT, d = [0, 4, 8].map(c => v[c] * k[0] + v[c + 1] * k[1] + v[c + 2] * k[2]);
            keyLight.position.set(d[0], d[1], d[2]);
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
        const nearest = {minFilter: THREE.NearestFilter, magFilter: THREE.NearestFilter, generateMipmaps: false};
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
        // What a layer the page draws of its own (scene_section, scene_volume) lays in the
        // see-through pass, which is drawn while any of these says so (the layers kit's ``seen``).
        const alsoSeeing = new Set<() => boolean>();
        // What is drawn brought up to date with what the page shows, at ``ratio`` of the canvas's
        // pixels to the page's; ``scale`` the times a CSS pixel's device pixels are drawn larger
        // (a snapshot's tiles), which every line is drawn as wide as. Whether the see-through pass
        // is drawn.
        function prepare(scale: number, ratio = fullRatio()) {
            if (renderer.getPixelRatio() !== ratio) renderer.setPixelRatio(ratio);
            renderer.getSize(size);
            if (size.x !== frame!.width || size.y !== frame!.height) renderer.setSize(frame!.width, frame!.height, false);
            syncBodies(); syncTextured(); syncGeology();
            // The see-through pass also lays the sections and sample markers shown; without
            // ``blended`` they are drawn opaque, after the solids.
            const see = blended && (seeing || texturedSeeing || geologySeeing || [...alsoSeeing].some(shown => shown()));
            syncGround(see); syncOverlays(see); syncCut();
 syncLogs(); syncCrossings(); syncFraming(); syncSlice();
            holeParts.forEach((part, i) => { for (const piece of part.pieces) for (const mesh of piece.meshes) mesh.visible = holeShown.has(i); });
            showLines(boundary, boundaryShown);
            for (const {shown, twins} of [...selection.meshes(), ...hovering.meshes()]) { const on = shown(); for (const twin of twins) twin.visible = on; }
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
        // The camera is moving while it has changed between frames drawn for the screen within the
        // last REST_MS. While it moves the frame is drawn at MOVING_RATIO; once it has rested that
        // long the page draws it again (``changed``), at the screen's own pixels, and the shown
        // surfaces' pick structures are built (prepareBounds).
        const REST_MS = 150;
        let lastCamera: number[] | null = null, movedAt = -Infinity, restTimer: ReturnType<typeof setTimeout> | undefined;
        function cameraMoved(f: SceneCameraFrame) {
            const now = [...Array.from(f.view), ...Array.from(f.projection), f.width, f.height];
            const moved = !!lastCamera && now.some((value, k) => value !== lastCamera![k]);
            lastCamera = now;
            return moved;
        }
        const moving = () => performance.now() - movedAt < REST_MS;
        function redraw() {
            if (!frame) return;
            if (cameraMoved(frame)) { movedAt = performance.now(); clearTimeout(restTimer); restTimer = setTimeout(() => { o.changed(); o.rested?.(); }, REST_MS); }
            paint(prepare(1, moving() ? Math.min(MOVING_RATIO, fullRatio()) : fullRatio()));
            if (!moving()) prepareBounds();
        }
        // Row ``row`` (from the top) of the frame cut into ``k`` by ``k`` tiles, each drawn on the
        // canvas at its own size and ``copy(column)`` called while it is there: a picture ``k``
        // times the frame's size, drawn a canvas at a time, so the graphics card never holds more
        // than the screen does (the snapshot, SceneSnapshot). Each tile is the frame's camera with
        // its projection narrowed to the tile, so whatever keeps a size on the screen (a hole's
        // least width, a marker, a dot) is drawn k times as large, as is the picture; every line
        // (SceneLines) is drawn k times as wide.
        function tileRow(row: number, k: number, copy: (column: number) => void) {
            if (!frame) return;
            const whole = frame, P = whole.projection;
            const see = prepare(k);
            for (let column = 0; column < k; column++) {
                // The tile's middle in the frame's normalised device coordinates, which the
                // narrowed projection moves to the middle of the canvas, k times as large.
                const cx = (2 * column + 1) / k - 1, cy = 1 - (2 * row + 1) / k, tile = Array.from(P);
                for (let c = 0; c < 4; c++) { tile[4 * c] = k * (P[4 * c] - cx * P[4 * c + 3]); tile[4 * c + 1] = k * (P[4 * c + 1] - cy * P[4 * c + 3]); }
                setCamera({...whole, projection: tile});
                backdropRows.value = [cy, 1 / k];
                paint(see);
                copy(column);
            }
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
        // Each hole trace, drill log, core pXRF track, point log, trench or outline the pointer
        // reaches, within 4 pixels of its drawn edge, and the point on it: where its drawn edge
        // lies nearest the pointer, and of those under the pointer the one drawn nearest the eye.
        // Each is listed once, in the order first reached; a feature's points are all offered
        // before the next feature's, so the nearest of all, the first on a tie, is the one a
        // single running best would keep (nearestOf).
        type Reached = {pick: ScenePick; gap: number; depth: number};
        function traces(px: number, py: number, width: number, height: number, accept?: (key: string) => boolean) {
            const f = frame!, reached = new Map<string, Reached>();
            // ``apart`` the pixels from the pointer to the drawn edge, ``depth`` how far in front
            // of the eye the drawn surface lies there.
            const offer = (key: string, apart: number, depth: number, point: Vec3) => {
                const best = reached.get(key);
                if (apart > PICK_PX || best && (apart > best.gap || (apart === best.gap && depth >= best.depth)) || !kept(point)) return;
                reached.set(key, {pick: {key, triangle: -1, point}, gap: apart, depth});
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
            return [...reached.values()];
        }
        // The trace a pick finds among those reached that ``accept`` takes: the nearest the
        // pointer, then the nearest the eye, the first reached on a tie.
        function nearestOf(reached: Reached[], accept?: (key: string) => boolean) {
            let best: Reached | null = null;
            for (const item of reached) if ((!accept || accept(item.pick.key)) && (!best || item.gap < best.gap || (item.gap === best.gap && item.depth < best.depth))) best = item;
            return best;
        }
        // The surfaces shown that a ray picks, by their bounding volume hierarchies; a sample
        // marker, which its vertex shader grows far off, is picked where it is drawn
        // (markers).
        function surfaces(accept?: (key: string) => boolean) {
            const found: Mesh3[] = [];
            root.updateMatrixWorld();
            root.traverseVisible(child => {
                const key = child.userData.key as string | undefined, mesh = child as Mesh3;
                // A fill is accepted by the ring under the pointer (cast).
                if (!pickable(key) || !mesh.isMesh || !mesh.frustumCulled && key!.startsWith("textured:") || (accept && !key!.startsWith("fill:") && !accept(key!))) return;
                found.push(mesh);
            });
            return found;
        }
        // The nearest surface the ray meets where the slice keeps it.
        function cast(candidates: Mesh3[], accept?: (key: string) => boolean) {
            for (const mesh of candidates) if (!mesh.geometry.boundsTree) mesh.geometry.computeBoundsTree();
            raycaster.firstHitOnly = !slice.mode;
            const vexag = frame?.vexag ?? 1;
            return raycaster.intersectObjects(candidates, false).find(hit => kept([hit.point.x, hit.point.y, hit.point.z / vexag]) && !!keyOfHit(hit) && (!accept || accept(keyOfHit(hit)))) ?? null;
        }
        // Each layer of sample markers drawn under a point on the screen, at its marker nearest
        // the eye, placed as its vertex shader places it (the CPU twin of MARKER_GLSL), and its
        // distance from the eye, in the layers' order.
        type Marked = {pick: ScenePick; distance: number};
        function markers(px: number, py: number, width: number, height: number, accept?: (key: string) => boolean) {
            const f = frame!, eye = f.eye, found: Marked[] = [];
            texturedLayers.forEach((built, i) => {
                let best: Marked | null = null;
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
                if (best) found.push(best);
            });
            return found;
        }
        // Everything drawn under a point on the screen that ``accept`` takes, gathered once: each
        // hole's trace, log, trench or outline within reach of it (a trench at the point of its
        // channel under the pointer, where one is), each surface the ray meets where the slice
        // keeps it and each layer of sample markers drawn there. ``first`` is what is drawn
        // there nearest the eye among those a narrower ``accept`` takes, a trace within reach
        // before any surface or marker: each feature is found as it would be alone, so ``first``
        // finds what a gathering for the narrower ``accept`` would. ``all`` gives every feature
        // ``accept`` takes once, at its point nearest the eye, ``first``'s first and the rest
        // nearest the eye first. The page reads the cursor's point and what lies under the
        // pointer from one gathering a frame.
        function under(x: number, y: number, accept?: (key: string) => boolean): SceneUnder | null {
            if (!frame) return null;
            const rect = canvas.getBoundingClientRect();
            if (x < rect.left || y < rect.top || x >= rect.right || y >= rect.bottom) return null;
            const px = x - rect.left, py = y - rect.top, f = frame, eye = f.eye;
            pointer.set(px / rect.width * 2 - 1, 1 - py / rect.height * 2);
            raycaster.setFromCamera(pointer, camera);
            // A body drawn as its surface knows the piece of each corner (surfaceShape).
            const found = (hit: NonNullable<ReturnType<typeof cast>>, key = keyOfHit(hit)): ScenePick => {
                const pieces = (hit.object as Mesh3).geometry.userData.pieces as Int32Array | undefined, piece = pieces && hit.face ? pieces[hit.face.a] : -1;
                return {key, triangle: hit.faceIndex ?? -1, point: [hit.point.x, hit.point.y, hit.point.z / f.vexag], ...(piece >= 0 ? {piece} : {})};
            };
            const reached = traces(px, py, rect.width, rect.height, accept).map(item => {
                const channel = /^trench:(\d+)$/.exec(item.pick.key), built = channel ? texturedLayers.get(+channel[1]) : undefined, inside = typeof built === "object" && built.meshes[0].visible ? cast(built.meshes) : null;
                return inside ? {...item, pick: found(inside, item.pick.key)} : item;
            });
            // Each surface's nearest meeting, every meeting where the slice is on (cast); a fill
            // is taken by the ring met.
            const shown = surfaces(accept);
            for (const mesh of shown) if (!mesh.geometry.boundsTree) mesh.geometry.computeBoundsTree();
            raycaster.firstHitOnly = !slice.mode;
            const hits = raycaster.intersectObjects(shown, false).filter(hit => kept([hit.point.x, hit.point.y, hit.point.z / f.vexag]) && !!keyOfHit(hit) && (!accept || accept(keyOfHit(hit))));
            const marked = markers(px, py, rect.width, rect.height, accept);
            const taking = (narrower?: (key: string) => boolean) => (key: string) => !narrower || narrower(key);
            function first(narrower?: (key: string) => boolean) {
                const take = taking(narrower), trace = nearestOf(reached, take);
                if (trace) return trace.pick;
                const hit = hits.find(item => take(keyOfHit(item)));
                let marker: Marked | null = null;
                for (const item of marked) if (take(item.pick.key) && (!marker || item.distance < marker.distance)) marker = item;
                if (marker && (!hit || marker.distance < hit.distance)) return marker.pick;
                return hit ? found(hit) : null;
            }
            function all(narrower?: (key: string) => boolean) {
                const take = taking(narrower), lead = first(narrower);
                if (!lead) return [];
                const seen = new Set([lead.key]), rest: Marked[] = [];
                const add = (pick: ScenePick, distance: number) => { if (seen.has(pick.key) || !take(pick.key)) return; seen.add(pick.key); rest.push({pick, distance}); };
                const drawn = (q: Vec3) => Math.hypot(q[0] - eye[0], q[1] - eye[1], q[2] * f.vexag - eye[2]);
                for (const item of reached) add(item.pick, drawn(item.pick.point));
                for (const hit of hits) add(found(hit), hit.distance);
                for (const item of marked) add(item.pick, item.distance);
                return [lead, ...rest.sort((a, b) => a.distance - b.distance).map(item => item.pick)];
            }
            return {first, all};
        }
        // Each shown surface's bounding volume hierarchy, which a pick reads, is built in the
        // browser's idle time, as many surfaces as each idle period holds and at least one, once a
        // frame has been drawn with the camera still and nothing loading: after the page opens,
        // after a switch between surfaces and blocks, and whenever a layer shown arrives. A pick
        // that comes first builds what it needs itself (under) by the same call, so a pick finds
        // the same either way; building them here only takes the wait off the reader's first
        // pointer move, which froze Nudengiin Khar's view for 0.25 to 0.5 s and Nergui Undur's
        // (328 surfaces at its opening view) for 0.7 to 1.0 s (10 December 2026). None is built
        // while the camera moves, so a turn never waits on one. A page that is never idle (a
        // browser that gives the idle time to nothing, as headless Chrome under virtual time may
        // not) still builds one every IDLE_WAIT_MS.
        const IDLE_WAIT_MS = 500;
        const idle: (run: (deadline?: IdleDeadline) => void) => unknown = typeof requestIdleCallback === "function" ? run => requestIdleCallback(run, {timeout: IDLE_WAIT_MS}) : run => setTimeout(run, 50);
        let boundsQueued = false;
        function prepareBounds() {
            if (boundsQueued) return;
            boundsQueued = true;
            idle(deadline => {
                boundsQueued = false;
                if (moving() || loading > 0 || !decoding) return;
                const waiting = [...new Set(surfaces().map(mesh => mesh.geometry).filter(shape => !shape.boundsTree))];
                let built = 0;
                for (const shape of waiting) {
                    shape.computeBoundsTree(); built++;
                    if (!deadline || deadline.timeRemaining() <= 0) break;
                }
                if (built < waiting.length) prepareBounds();
            });
        }

        return {
            show, opacity, colour, under, moving, setCamera, redraw, tileRow, outline: selection.outline, hover: hovering.outline, state, clip, measure,
            cross, sketch,
            /** Loads still in flight: images, geometry and rings in files beside the page, and the
                surface decoder while it compiles (the layers written into the page wait for it). */
            pending: () => loading + (decoding ? 0 : 1),
            /** Whether see-through surfaces are blended (``blended``); else they are drawn opaque. */
            transparency: blended,
            /** What the last frame drew, over all its renderings, and what is on the graphics card,
                for measuring; ``samples`` the canvas's multisampling; ``bounds`` how many of the
                surfaces shown that a pick reads have their bounding volume hierarchy built, of
                how many; ``bodies`` how many bodies hold a drawing and how many hold their cells
                alone until they are next shown (``stale``). */
            stats: () => ({calls: renderer.info.render.calls, triangles: renderer.info.render.triangles, geometries: renderer.info.memory.geometries, textures: renderer.info.memory.textures,
                programs: renderer.info.programs?.length ?? 0, samples: o.context.getParameter(o.context.SAMPLES) as number,
                bounds: ((shown: Mesh3[]) => [shown.filter(mesh => mesh.geometry.boundsTree).length, shown.length])(surfaces()),
                bodies: ((held: Built[]) => [held.filter(built => !built.stale).length, held.filter(built => built.stale).length])([...bodies.values()].filter((built): built is Built => typeof built === "object"))}),
            outlined: selection.outlined,
            rest: () => { movedAt = -Infinity; clearTimeout(restTimer); },
            /** The piece of body ``body`` at or nearest ``point`` (absolute, in true metres), by
                its cells (SceneCellBodies.pieces); null where its cells have not arrived or none
                is near. */
            pieceAt: (body: number, point: ArrayLike<number>) => pieceAt(body, point),
            /** The depth-to-top droppers drawn, as pairs of points (east, north and RL in the
                scene's coordinates, from a body's top up to the ground); none for none. */
            droppers: (points: ArrayLike<number>) => { dropperPoints = points; },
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
                (``toLinear``), the scene style, the largest texture the device takes, the
                see-through pass (``seeThrough`` takes a material into it, ``seePass`` is the pass
                in progress and ``SEE_OUTPUT`` the GLSL writing a fragment's ``rgb`` at ``a`` for
                it, and ``seen`` whether a layer lays anything in it) and how faint the view draws
                what it holds less firmly (``faint``). */
            layers: {material, bodyMaterial, stencil, behind, seeThrough, seePass, SEE_OUTPUT, seen: (shown: () => boolean) => { alsoSeeing.add(shown); }, faint: FAINT,
                add: keyed, remove: (object: Object3) => { root.remove(object); },
                LAYER, ORDER, MARKED, toLinear, style: o.style, maxTexture: renderer.capabilities.maxTextureSize},
            /** The pieces each hole is drawn with, for measuring: its trace, then its sleeves, each
                with its colour, its least width and its casing's pixels on each side (0 for none),
                its casing's colour and the stretches of line it is drawn in. */
            holeSymbols: () => [...holeParts].map(([hole, part]) => ({hole, pieces: part.pieces.map(piece => ({colour: piece.colour, width: piece.width, casing: piece.casing,
                casingColour: (piece.meshes[0]?.material as Material3 | undefined)?.uniforms.lineCasing?.value ?? null, stretches: piece.stretches}))})),
        } satisfies SceneEngineApi & Record<string, unknown>;
    }
    // The weights of a ground cell's south-west, south-east, north-west and north-east nodes at a
    // point (tx, ty) across it, each 0 to 1 from its south-west node, on the flat triangle the
    // ground is drawn with there: every cell is split along its diagonal from the south-west to
    // the north-east node, ``upper`` its north-west half (where ty exceeds tx unless said). The
    // engine hangs things on the same triangles (scene_grid.drawn_ground), and the page reads
    // the drawn ground's height at a collar by them.
    function groundTriangle(tx: number, ty: number, upper = ty > tx): [number, number, number, number] {
        return upper ? [1 - ty, 0, ty - tx, tx] : [1 - tx, tx - ty, 0, ty];
    }
    return {context, create, groundTriangle};
})();
