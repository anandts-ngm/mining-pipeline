// scene_three.js is generated from scene_three.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The 3-D view drawn by three.js (the global THREE of vendor_three.js), the first stage of the
   move the owner decided on 4 December 2026: the ground with its image, the shells and the
   deposit bodies with their glow, the drill holes, the outlines on the ground, picking, and an
   outline round the feature whose details are open. The page chooses it by its address
   (SceneEngine); the page around it, its camera, labels and details are the same as with the
   page's own WebGL.

   It draws as the page's own WebGL does, from the page's reading of the scene document and with
   the same GLSL where both draw alike: a body's light (SceneShading.GLSL), a hole's trace
   (SceneDrillLogs.GLSL), the dots of a part beyond the depth of investigation and of the areas'
   outlines (ThreeEngineOptions). Positions are scene-relative and in true metres; one group
   stretches every height by the vertical exaggeration, so the camera's matrices are the page's
   own. Every shader works in sRGB, as the legends hold their colours and as the page's own WebGL
   does, and three.js writes its result to the canvas unconverted (an output colour space of
   linear sRGB is three.js's "no conversion"); ground images are read as they are stored. So a
   colour drawn unlit is its legend's colour exactly, and blending happens on the same numbers in
   both engines. Every surface is drawn from both sides, as the page's own WebGL draws them: the
   faces of a shell contoured from a model turn either way. */
const SceneThree = (() => {
    type Mesh3 = InstanceType<typeof THREE.Mesh>;
    type Material3 = InstanceType<typeof THREE.ShaderMaterial>;
    type Object3 = Mesh3 | InstanceType<typeof THREE.Line>;
    type Uniform = {value: unknown};

    // The stencil's bits. MARKED, HALO and GLOWING are the page's own: MARKED where a solid is
    // drawn, which the ground is laid over at the ground opacity over solids; HALO where a glowing
    // body's halo faces the eye unhidden by any solid in front of it; GLOWING where the glowing
    // body itself is drawn, which its halo leaves alone. HOLE where a drill hole is drawn, which
    // the ground leaves to it, so a hole shows whole through the ground as the page draws it.
    // SELECTED where the feature whose details are open lies on the screen, which its outline
    // goes round.
    const MARKED = 1, HALO = 2, GLOWING = 4, HOLE = 8, SELECTED = 16;
    // The order things are drawn in. three.js draws every opaque object before any blended one,
    // each by this order. The halos' stencil is set after the solids and before the ground, so
    // only a solid hides a halo; the ground over the solids, the halos and the lines are blended
    // after the opaque ground, the lines after them so nothing fades them, and the outline of
    // the feature whose details are open last of all.
    const ORDER = {backdrop: -10, solid: 0, haloMask: 1, ground: 2, groundOver: 3, haloGlow: 4, lines: 5, selectedMask: 6, selectedOutline: 7};
    // The pixels a pick reaches beyond a hole's trace or an outline, as the page's own picking
    // reads a disc of 4 pixels about the pointer.
    const PICK_PX = 4;
    // The outline round the feature whose details are open: OUTLINE_PX pixels wide, outside its
    // silhouette, in Blueprint's blue 4 (the page's --bp-blue-4), the selection blue of
    // Blueprint's dark theme. Blue 5, the page's own accent and focus ring, lies 5.5 CIEDE2000
    // from the porphyry Mo bodies' light blue; blue 4 lies 16.8 from it and further from every
    // other body colour, 26 from the glow's white, 33 from the proposed holes' aquamarine, 48.5
    // from the shells' red-orange and 42.8 from the backdrop's dark foot. It is drawn opaque, in
    // its one colour: an outline added to the picture (three.js's OutlinePass) whitens wherever
    // it crosses a bright body, and white says glow.
    const OUTLINE_PX = 3, OUTLINE_RGB = [0x4c / 255, 0x90 / 255, 0xf0 / 255];
    // The licence boundary's red, as the page draws it.
    const BOUNDARY_RGB = [0.95, 0.2, 0.2];
    // An outline or the licence boundary is lit by how far the view looks down on it, as the page
    // lights a line: its normal is the world's up, its light the page's key direction.
    const LINE_FRAGMENT = `uniform vec3 colour;uniform float alpha;uniform vec3 up;
void main(){float d=abs(dot(up,normalize(vec3(0.4,0.3,0.85))));gl_FragColor=vec4(colour*(0.45+0.55*d),alpha);}`;
    const PLAIN_VERTEX = "void main(){gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}";
    // A body's light, as the page's: wp the point in true metres, vn the normal in view space
    // (heights stretched), vpos the point in view space and vd its distance from the eye.
    const BODY_VERTEX = `uniform float vexag;varying vec3 wp;varying vec3 vn;varying vec3 vpos;varying float vd;
void main(){vec4 world=modelMatrix*vec4(position,1.);wp=vec3(world.xy,world.z/vexag);vec4 seen=viewMatrix*world;vpos=seen.xyz;vd=length(vpos);vn=normalMatrix*normal;gl_Position=projectionMatrix*seen;}`;
    // A surface pushed out along its normals by ``inflate`` pixels: a glowing body's halo and the
    // outline round the feature whose details are open.
    const INFLATED_VERTEX = `uniform float vexag;uniform float pxm;uniform float inflate;varying vec3 vn;varying vec3 vpos;
void main(){vec4 world=modelMatrix*vec4(position,1.);vec3 n=normalize(vec3(normal.xy,normal.z/vexag));vec3 q=world.xyz+n*inflate*length(cameraPosition-world.xyz)*pxm;vec4 seen=viewMatrix*vec4(q,1.);vpos=seen.xyz;vn=mat3(viewMatrix)*n;gl_Position=projectionMatrix*seen;}`;

    let patched = false;

    // The canvas's WebGL 2 context as three.js draws with it, asked for before the page makes any
    // of its own: with a stencil for the masks above, and opaque, as the backdrop fills every
    // pixel. Null where the browser gives none, and the page then draws with its own WebGL.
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
        const renderer = new THREE.WebGLRenderer({canvas, context: o.context});
        renderer.outputColorSpace = THREE.LinearSRGBColorSpace;
        renderer.setPixelRatio(window.devicePixelRatio || 1);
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
            stipple: {value: [1, 0, 1, o.stipple.px]}, dots: {value: [o.dotted.px, o.dotted.spacing, 0]},
        };
        function material(vertexShader: string, fragmentShader: string, own: Record<string, Uniform>, settings: Partial<Material3> = {}) {
            const made = new THREE.ShaderMaterial({vertexShader, fragmentShader, uniforms: {...shared, ...own}, side: THREE.DoubleSide});
            Object.assign(made, settings);
            return made;
        }
        // Stencil: ``ref`` written to the bits of ``writeMask`` wherever a fragment is drawn, and
        // drawn only where the bits of ``funcMask`` compare to ``ref`` by ``func``.
        function stencil(made: Material3, ref: number, writeMask: number, func?: Material3["stencilFunc"], funcMask = 0xff) {
            made.stencilWrite = true; made.stencilRef = ref; made.stencilWriteMask = writeMask; made.stencilFuncMask = funcMask;
            if (func !== undefined) made.stencilFunc = func;
            if (writeMask) made.stencilZPass = THREE.ReplaceStencilOp;
            return made;
        }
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
        function keyed<T extends Object3>(object: T, key: string, order: number) { object.userData.key = key; object.renderOrder = order; root.add(object); return object; }
        const pickable = (key: string | undefined) => !!key && /^(body|beyond|ground)(:|$)/.test(key);

        // The backdrop: the page's gradient from slate at the top of the view to a dark foot,
        // behind everything and writing no depth.
        const backdrop = new THREE.Mesh(geometry(new Float32Array([-1, -1, 0, 1, -1, 0, -1, 1, 0, 1, 1, 0]), null, [0, 1, 3, 0, 3, 2]),
            material("varying float t;void main(){t=position.y*.5+.5;gl_Position=vec4(position.xy,1.,1.);}",
                "uniform vec3 top;uniform vec3 foot;varying float t;void main(){gl_FragColor=vec4(mix(foot,top,t),1.);}",
                {top: {value: SceneShading.BACKDROP_TOP}, foot: {value: SceneShading.BACKDROP_BOTTOM}}, {depthTest: false, depthWrite: false}));
        backdrop.frustumCulled = false; backdrop.renderOrder = ORDER.backdrop; scene.add(backdrop);

        // ------------------------------------------------------------------ the ground
        const G = o.ground;
        let groundShown = true, groundImage = -1, ground: {opaque: Mesh3; over: Mesh3; materials: Material3[]} | null = null, loading = 0;
        const textures = new Map<number, InstanceType<typeof THREE.Texture> | "loading" | "error">();
        // The page's ground mesh (its nodes, normals and the cells the terrain covers), each image
        // drawn over its extent and the relief beyond it, as the page draws its ground.
        function buildGround() {
            if (!G) return null;
            const index: number[] = [];
            for (let j = 0; j < G.ny - 1; j++) for (let i = 0; i < G.nx - 1; i++) {
                if (!G.supported[j * (G.nx - 1) + i]) continue;
                const a = j * G.nx + i, b = a + 1, c = a + G.nx, d = c + 1;
                index.push(a, b, d, a, d, c);
            }
            const nodes = G.nodes(), shape = geometry(local(nodes.positions), nodes.normals, index), relief = o.relief;
            const make = (alpha: number) => material(
                "uniform float vexag;varying vec3 wp;varying vec3 gn;void main(){vec4 world=modelMatrix*vec4(position,1.);wp=vec3(world.xy,world.z/vexag);gn=normal;gl_Position=projectionMatrix*viewMatrix*world;}",
                `uniform sampler2D map;uniform int hasMap;uniform vec4 box;uniform vec3 relief;uniform vec3 sun;uniform float alpha;varying vec3 wp;varying vec3 gn;
void main(){vec4 c=vec4(0.);if(hasMap==1){vec2 at=vec2((wp.x-box.x)/(box.z-box.x),(wp.y-box.y)/(box.w-box.y));if(at.x>=0.&&at.x<=1.&&at.y>=0.&&at.y<=1.)c=texture2D(map,at);}
 vec3 shade=relief*(${relief.shadow.toFixed(3)}+${(1 - relief.shadow).toFixed(3)}*max(dot(normalize(gn),sun),0.));
 gl_FragColor=vec4(mix(shade,c.rgb,c.a),alpha);}`,
                {map: {value: null}, hasMap: {value: 0}, box: {value: [0, 0, 1, 1]}, relief: {value: relief.colour}, sun: {value: relief.sun}, alpha: {value: alpha}});
            // The ground is opaque where nothing is beneath it and laid over the solids beneath it
            // at the ground opacity over solids, so they show through it (the page's MARKED
            // pixels); a hole's pixels are left to the hole.
            const opaque = keyed(new THREE.Mesh(shape, stencil(make(1), 0, 0, THREE.EqualStencilFunc, MARKED | HOLE)), "ground", ORDER.ground);
            const overMaterial = stencil(make(S.ground_opacity_over_solids ?? 0.4), MARKED, 0, THREE.EqualStencilFunc, MARKED | HOLE);
            Object.assign(overMaterial, {transparent: true, depthWrite: false});
            const over = keyed(new THREE.Mesh(shape, overMaterial), "ground", ORDER.groundOver);
            return {opaque, over, materials: [opaque.material as Material3, overMaterial]};
        }
        function groundTexture(index: number) {
            const known = textures.get(index);
            if (known) return known === "loading" || known === "error" ? null : known;
            const record = S.surfaces?.[index];
            if (!record?.image) return null;
            textures.set(index, "loading"); loading++;
            const done = (outcome: InstanceType<typeof THREE.Texture> | "error") => { textures.set(index, outcome); loading--; o.changed(); };
            SceneAssets.load<string>(record.image).then(uri => {
                const image = new Image();
                image.onload = () => {
                    const texture = new THREE.Texture(image), picture = (record.interpolation ?? (record.image_kind === "picture" ? "linear" : "nearest")) === "linear";
                    // A picture is drawn linearly between its pixels, a data image close up by
                    // nearest pixel so each cell shows whole; far off both are mipmapped, a class
                    // image by nearest pixel throughout so its classes never blend.
                    texture.magFilter = picture ? THREE.LinearFilter : THREE.NearestFilter;
                    texture.minFilter = record.classes ? THREE.NearestFilter : THREE.LinearMipmapLinearFilter;
                    texture.generateMipmaps = !record.classes;
                    texture.anisotropy = record.classes ? 1 : Math.min(16, renderer.capabilities.getMaxAnisotropy());
                    texture.needsUpdate = true;
                    done(texture);
                };
                image.onerror = () => done("error");
                image.src = uri;
            }).catch(() => done("error"));
            return null;
        }
        function syncGround() {
            if (groundShown && !ground) ground = buildGround();
            if (!ground) return;
            ground.opaque.visible = ground.over.visible = groundShown;
            const texture = groundImage >= 0 ? groundTexture(groundImage) : null, ex = groundImage >= 0 ? S.surfaces![groundImage].extent : null;
            for (const made of ground.materials) {
                made.uniforms.map.value = texture; made.uniforms.hasMap.value = texture ? 1 : 0;
                if (ex) made.uniforms.box.value = [ex[0] - O[0], ex[1] - O[1], ex[2] - O[0], ex[3] - O[1]];
            }
        }

        // ------------------------------------------------------------------ shells and bodies
        // ``faces`` are the whole drawn surface's triangles, as its record holds them, whatever the
        // small-pieces switch leaves drawn: a piece of it is a run of them (solid_pieces).
        type Built = {mesh: Mesh3; halos: Mesh3[]; beyond: Mesh3 | null; faces: ArrayLike<number>};
        const bodies = new Map<number, Built | "loading" | "error" | "empty">(), bodyShown = new Set<number>(), beyondShown = new Set<number>();
        // The record each shell was installed from, which it is installed from again when the
        // page's small-pieces switch changes what it draws (reshape), without loading its file
        // again.
        const records = new Map<number, SceneBody & SceneMeshRecord>();
        // Which way a closed surface's faces turn: 1 where the normals its faces give point out of
        // it, by the sign of the volume they enclose (the page's outwardSign).
        function outward(v: ArrayLike<number>, f: ArrayLike<number>) {
            let volume = 0;
            for (let k = 0; k < f.length; k += 3) {
                const a = f[k] * 3, b = f[k + 1] * 3, c = f[k + 2] * 3;
                volume += v[a] * (v[b + 1] * v[c + 2] - v[b + 2] * v[c + 1]) - v[a + 1] * (v[b] * v[c + 2] - v[b + 2] * v[c]) + v[a + 2] * (v[b] * v[c + 1] - v[b + 1] * v[c]);
            }
            return volume < 0 ? -1 : 1;
        }
        // A glowing deposit body is whitened toward its silhouette by its glow (glow.x), the page's
        // GLOW_GLSL; a striped shell takes its stripes; a part beyond the depth of investigation its
        // dots (the page's STIPPLE_GLSL, ``dotted``).
        const bodyFragment = (dotted: boolean) => `${SceneShading.GLSL}uniform vec3 colour;uniform vec3 glow;uniform int stripes;uniform vec3 up;varying vec3 wp;varying vec3 vn;varying vec3 vpos;varying float vd;${dotted ? o.stipple.glsl : ""}
void main(){vec3 m=normalize(vn);if(m.z<0.)m=-m;vec3 rgb=shaded(colour,m,up);
 if(glow.x>0.){float toward=dot(normalize(vn),normalize(-vpos))*glow.z;rgb=mix(rgb,vec3(1.),glow.x*pow(1.-abs(toward),2.));}
 if(stripes==1&&fract((wp.x+wp.y+wp.z)/18.)<0.35)rgb*=0.55;${dotted ? "rgb*=mix(1.,.55,stippled(normalize(vn)));" : ""}
 gl_FragColor=vec4(rgb,1.);}`;
        // A glowing body's halo: the body pushed out by the halo's pixels, its faces turned to the
        // eye only, in white at up to the halo's alpha of its glow, fading toward its own
        // silhouette (the page's GLOW_GLSL with glow.y 1).
        const HALO_FRAGMENT = `uniform vec3 glow;uniform float alpha;varying vec3 vn;varying vec3 vpos;
void main(){float toward=dot(normalize(vn),normalize(-vpos))*glow.z;if(toward<=0.)discard;gl_FragColor=vec4(1.,1.,1.,clamp(alpha*glow.x*pow(toward,1.2),0.,1.));}`;
        function surface(r: SceneMeshRecord, cell: number | undefined) {
            const v = o.vertices(r), all = o.faces(r), drawn = o.drawnFaces(v, all, cell);
            if (!drawn.length) return null;
            return {v, all, shape: geometry(local(v), SceneShading.smoothNormals(v, all), drawn)};
        }
        function installBody(i: number, r: SceneBody & SceneMeshRecord) {
            records.set(i, r);
            const bd = S.bodies[i], cell = bd.display_cell_m ?? undefined, source = r.doi_solid ?? r, made = surface(source, cell);
            if (!made) { bodies.set(i, "empty"); return; }
            const glow = o.glow(i), out = bd.deposit ? outward(made.v, made.all) : 1;
            const own = stencil(material(BODY_VERTEX, bodyFragment(false), {colour: {value: bd.colour}, glow: {value: [glow, 0, out]}, stripes: {value: bd.pattern === "stripes" ? 1 : 0}}),
                glow > 0 ? MARKED | GLOWING : MARKED, MARKED | GLOWING);
            const mesh = keyed(new THREE.Mesh(made.shape, own), `body:${i}`, ORDER.solid), halos: Mesh3[] = [];
            if (glow > 0) {
                const halo = (alpha: number) => ({glow: {value: [glow, 1, out]}, inflate: {value: o.halo.px * out}, alpha: {value: alpha}});
                const mask = stencil(material(INFLATED_VERTEX, HALO_FRAGMENT, halo(1), {colorWrite: false, depthWrite: false}), HALO, HALO);
                const lit = stencil(material(INFLATED_VERTEX, HALO_FRAGMENT, halo(o.halo.alpha), {depthTest: false, depthWrite: false, transparent: true, blending: THREE.AdditiveBlending}),
                    HALO, 0, THREE.EqualStencilFunc, HALO | GLOWING);
                halos.push(keyed(new THREE.Mesh(made.shape, mask), "", ORDER.haloMask), keyed(new THREE.Mesh(made.shape, lit), "", ORDER.haloGlow));
            }
            // A shell's part beyond its depth of investigation: its shell's colour, dotted, a
            // little behind every solid so a solid wins where they meet.
            let beyond: Mesh3 | null = null;
            const part = r.beyond_doi ? surface(r.beyond_doi, cell) : null;
            if (part) {
                const dotted = stencil(material(BODY_VERTEX, bodyFragment(true), {colour: {value: bd.colour}, glow: {value: [0, 0, 1]}, stripes: {value: 0}},
                    {polygonOffset: true, polygonOffsetFactor: 2, polygonOffsetUnits: 2}), MARKED, MARKED | GLOWING);
                beyond = keyed(new THREE.Mesh(part.shape, dotted), `beyond:${i}`, ORDER.solid);
            }
            bodies.set(i, {mesh, halos, beyond, faces: made.all});
            o.installed(i, SceneInspection.vertexBounds(made.v), source);
        }
        function syncBodies() {
            S.bodies.forEach((bd, i) => {
                const on = bodyShown.has(i);
                if (on && !bodies.has(i)) {
                    // A body written into the page is installed in this frame; one in a file beside
                    // the page once the file has loaded and been verified.
                    if (!bd.geometry) installBody(i, bd as SceneBody & SceneMeshRecord);
                    else {
                        bodies.set(i, "loading"); loading++;
                        SceneAssets.load<SceneLayerGeometry>(bd.geometry).then(g => installBody(i, {...bd, ...g} as SceneBody & SceneMeshRecord))
                            .catch(() => bodies.set(i, "error")).finally(() => { loading--; o.changed(); });
                    }
                }
                const built = bodies.get(i);
                if (typeof built !== "object") return;
                built.mesh.visible = on;
                for (const halo of built.halos) halo.visible = on;
                if (built.beyond) built.beyond.visible = on && beyondShown.has(i);
            });
        }

        // A shell whose drawn triangles the page changed (the small-pieces switch) is installed
        // again from its record; one not yet installed takes the switch as it is when it is.
        function reshape(key: string) {
            const match = /^body:(\d+)$/.exec(key), i = match ? +match[1] : -1, record = records.get(i);
            if (!record) return;
            const built = bodies.get(i);
            if (typeof built === "object") {
                for (const mesh of [built.mesh, ...built.halos, ...(built.beyond ? [built.beyond] : [])]) {
                    root.remove(mesh); mesh.geometry.dispose(); (mesh.material as Material3).dispose();
                }
            }
            bodies.delete(i);
            installBody(i, record);
            if (outlined && new RegExp(`^(body|beyond|piece):${i}(:|$)`).test(outlined)) { const open = outlined; outline(null); outline(open); }
        }

        // ------------------------------------------------------------------ drill holes
        const ds = o.drillStyle;
        const HOLE_VERTEX = `uniform float vexag;${SceneDrillLogs.GLSL}void main(){vec4 world=modelMatrix*vec4(position,1.);vec3 q=drillPlace(world.xyz,normal,uv,vexag);gl_Position=projectionMatrix*viewMatrix*vec4(q,1.);}`;
        const HOLE_FRAGMENT = "uniform vec3 colour;uniform vec3 halo;varying float vf;varying float vh;void main(){gl_FragColor=vec4(mix(halo,colour,smoothstep(0.18,0.45,vf)),1.);}";
        function tube(path: Vec3[], colour: Colour, radius: number, minimumPx: number) {
            const made = SceneDrillLogs.tubeGeometry([path], radius, ds.tube_sides);
            if (!made.indices.length) return null;
            const traced = stencil(material(HOLE_VERTEX, HOLE_FRAGMENT, {colour: {value: colour}, halo: {value: ds.trace_halo_color}, drill: {value: 1}, drillSize: {value: [radius, minimumPx, ds.track_width_m, ds.track_minimum_px]}}), HOLE, HOLE);
            const mesh = new THREE.Mesh(geometry(local(made.positions), made.normals, made.indices, made.uvs ?? null), traced);
            mesh.frustumCulled = false;
            return mesh;
        }
        // Each hole is drawn as the page draws it: a proposed hole in the one planned colour, wider
        // where it is its calculation's best, with a sleeve wider still over its target intervals;
        // a drilled one in its campaign's colour. A trace is picked by its distance on the screen
        // from the traced path and its drawn half-width.
        const holeParts = new Map<number, {meshes: Mesh3[]; path: Vec3[]; half: (metre: number) => number}>(), holeShown = new Set<number>();
        o.holes.forEach((hole, i) => {
            if (!hole.path) return;
            const p = hole.h.proposal, proposed = hole.kind === "proposed", meshes: Mesh3[] = [];
            const colour = proposed ? ds.planned_color : hole.kind === "historical" ? ds.historical_color : ds.actual_color;
            const radius = proposed && p?.best ? ds.proposed_best_radius_m : ds.radius_m, minimum = ds.trace_minimum_px + (radius > ds.radius_m ? 2 : 0);
            const trace = tube(hole.path, colour, radius, minimum);
            if (trace) meshes.push(trace);
            if (proposed) for (const zone of p?.intervals || []) {
                if (zone.kind !== "target zone" && zone.kind !== "deposit body") continue;
                const piece = SceneDrillLogs.along(hole.path, zone.from_m, zone.to_m), sleeve = piece && tube(piece, colour, ds.proposed_target_radius_m, ds.trace_minimum_px + 4);
                if (sleeve) meshes.push(sleeve);
            }
            for (const mesh of meshes) keyed(mesh, `hole:${i}`, ORDER.solid);
            holeParts.set(i, {meshes, path: hole.path, half: metre => Math.max(radius / Math.max(metre, 1e-9), minimum / 2)});
        });

        // ------------------------------------------------------------------ outlines on the ground
        // A line on the ground follows the relief, densified to about one terrain cell (the
        // page's densify).
        function densify(points: number[][]) {
            const out: number[][] = [];
            points.forEach((p, i) => {
                if (i > 0 && o.groundStep > 0) {
                    const q = points[i - 1], n = Math.min(300, Math.floor(Math.hypot(p[0] - q[0], p[1] - q[1]) / o.groundStep));
                    for (let k = 1; k <= n; k++) { const t = k / (n + 1); out.push([q[0] + (p[0] - q[0]) * t, q[1] + (p[1] - q[1]) * t]); }
                }
                out.push([p[0], p[1]]);
            });
            return out;
        }
        // A ribbon laid on the ground at its lift; a dotted one carries its across direction and
        // its distance along, which widen it on the screen as a hole's trace is widened and lay
        // its dots (the page's ribbon and dottedRibbon).
        function ribbon(points: number[][], lift: number, half: number, dotted: boolean) {
            const d = densify(points), v: number[] = [], n: number[] = [], uv: number[] = [];
            let along = 0;
            for (let i = 1; i < d.length; i++) {
                const a = d[i - 1], b = d[i], ux = b[0] - a[0], uy = b[1] - a[1], L = Math.hypot(ux, uy);
                if (L < 1e-6) continue;
                const cx = -uy / L, cy = ux / L, nx = cx * half, ny = cy * half, az = o.groundZ(a[0], a[1]) + lift, bz = o.groundZ(b[0], b[1]) + lift, s0 = along, s1 = along + L;
                along = s1;
                v.push(a[0] - nx, a[1] - ny, az, a[0] + nx, a[1] + ny, az, b[0] + nx, b[1] + ny, bz, a[0] - nx, a[1] - ny, az, b[0] + nx, b[1] + ny, bz, b[0] - nx, b[1] - ny, bz);
                for (const side of [-1, 1, 1, -1, 1, -1]) n.push(cx * side, cy * side, 0);
                uv.push(1, s0, 1, s0, 1, s1, 1, s0, 1, s1, 1, s1);
            }
            if (!v.length) return null;
            return {shape: geometry(local(v), dotted ? n : null, null, dotted ? uv : null), path: d.map(p => [p[0], p[1], o.groundZ(p[0], p[1]) + lift] as Vec3)};
        }
        const DOTTED_VERTEX = `uniform float vexag;varying vec2 vuv;varying float vd;${SceneDrillLogs.GLSL}void main(){vec4 world=modelMatrix*vec4(position,1.);vec3 q=drillPlace(world.xyz,normal,uv,vexag);vuv=uv;vec4 seen=viewMatrix*vec4(q,1.);vd=length(seen.xyz);gl_Position=projectionMatrix*seen;}`;
        const DOTTED_FRAGMENT = `uniform vec3 colour;uniform vec3 dots;varying vec2 vuv;varying float vd;${o.dotted.glsl}void main(){float a=0.95*dotted(vuv.y);if(a<=0.)discard;gl_FragColor=vec4(colour,a);}`;
        const overlays = new Map<number, Mesh3[] | "loading" | "error">(), overlayShown = new Set<number>(), ringPaths = new Map<string, Vec3[]>();
        const overlayHalf = (ov: SceneOverlay) => o.ribbon / 2 * (ov.line_style === "dotted" ? 1 : ov.line_width ?? 1);
        function installOverlay(oi: number, rings: OverlayRing[]) {
            const ov = S.overlays![oi], colours = new Map(ov.classes.map(c => [c.key, c.colour] as const)), meshes: Mesh3[] = [], dotted = ov.line_style === "dotted", half = overlayHalf(ov);
            rings.forEach((ring, ri) => {
                const made = ribbon(ring.pts, o.lift * (ring.lift || 1), half, dotted);
                if (!made) return;
                const colour = colours.get(ring.cls!) || [0.9, 0.5, 0.1];
                const drawn = dotted
                    ? material(DOTTED_VERTEX, DOTTED_FRAGMENT, {colour: {value: colour}, drill: {value: 1}, drillSize: {value: [half, o.dotted.px, 0, 0]}}, {transparent: true, depthWrite: false})
                    : material(PLAIN_VERTEX, LINE_FRAGMENT, {colour: {value: colour}, alpha: {value: 0.95}}, {transparent: true, depthWrite: false});
                const mesh = keyed(new THREE.Mesh(made.shape, drawn), `overlay:${oi}:${ri}`, ORDER.lines);
                mesh.frustumCulled = false;
                meshes.push(mesh);
                ringPaths.set(`overlay:${oi}:${ri}`, made.path);
            });
            overlays.set(oi, meshes);
        }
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
                if (Array.isArray(built)) for (const mesh of built) mesh.visible = on;
            });
        }
        // The licence boundary, a line one pixel wide, half a lift above the ground.
        const boundary = (S.boundary || []).map(ring => {
            const v: number[] = [];
            for (const p of densify(ring)) v.push(p[0], p[1], o.groundZ(p[0], p[1]) + o.lift * 0.5);
            const line = new THREE.Line(geometry(local(v)), material(PLAIN_VERTEX, LINE_FRAGMENT, {colour: {value: BOUNDARY_RGB}, alpha: {value: 1}}, {transparent: true}));
            line.frustumCulled = false;
            return keyed(line, "boundary", ORDER.lines);
        });
        let boundaryShown = true;

        // ------------------------------------------------------------------ showing
        function show(key: string, on: boolean) {
            const [kind, first] = key.split(":"), index = first === undefined ? -1 : +first;
            const set = (members: Set<number>) => { if (on) members.add(index); else members.delete(index); };
            if (kind === "body") set(bodyShown);
            else if (kind === "beyond") set(beyondShown);
            else if (kind === "hole") set(holeShown);
            else if (kind === "overlay") set(overlayShown);
            else if (kind === "boundary") boundaryShown = on;
            else if (key === "ground") groundShown = on;
            else if (kind === "ground") { if (on) groundImage = index; else if (groundImage === index) groundImage = -1; }
        }

        // ------------------------------------------------------------------ the outline
        // The feature whose details are open is outlined by its own surface twice more: once to
        // mark its silhouette in the stencil, untested for depth, and once pushed out by
        // OUTLINE_PX pixels, drawn only outside that silhouette. So the outline goes round the
        // whole feature wherever the ground or another body hides part of it.
        const selectedMask = stencil(material(PLAIN_VERTEX, "void main(){gl_FragColor=vec4(0.);}", {}, {colorWrite: false, depthTest: false, depthWrite: false, transparent: true}), SELECTED, SELECTED);
        const selectedInflate = {value: OUTLINE_PX};
        const selectedOutline = stencil(material(INFLATED_VERTEX, "uniform vec3 colour;void main(){gl_FragColor=vec4(colour,1.);}", {colour: {value: OUTLINE_RGB}, inflate: selectedInflate},
            {depthTest: false, depthWrite: false, transparent: true}), SELECTED, 0, THREE.NotEqualStencilFunc, SELECTED);
        let outlined: string | null = null, outlineMeshes: {source: Mesh3; twins: Mesh3[]; own: Mesh3["geometry"] | null}[] = [];
        function outlineBy(source: Mesh3, shape: Mesh3["geometry"], own: boolean) {
            const index = shape.index;
            // Pushed out of a closed surface, whichever way its faces turn.
            selectedInflate.value = OUTLINE_PX * (index ? outward(shape.attributes.position.array, index.array) : 1);
            outlineMeshes.push({source, own: own ? shape : null,
                twins: [keyed(new THREE.Mesh(shape, selectedMask), "", ORDER.selectedMask), keyed(new THREE.Mesh(shape, selectedOutline), "", ORDER.selectedOutline)]});
        }
        // One piece of a shell's drawn surface (piece:<shell>:<piece>): its run of the surface's
        // triangles, with copies of the vertices they use, so it can be let go of when the outline
        // moves without touching the shell's own buffers; null where the pieces do not count the
        // surface.
        function pieceShape(key: string) {
            const match = /^piece:(\d+):(\d+)$/.exec(key), built = match ? bodies.get(+match[1]) : undefined;
            const pieces = match ? S.bodies[+match[1]]?.solid_pieces : undefined, k = match ? +match[2] : -1;
            if (typeof built !== "object" || !pieces || !(k < pieces.faces.length) || pieces.faces.reduce((sum, count) => sum + count, 0) * 3 !== built.faces.length) return null;
            const start = pieces.faces.slice(0, k).reduce((sum, count) => sum + count, 0) * 3, end = start + pieces.faces[k] * 3;
            const from = built.mesh.geometry.attributes, renumbered = new Map<number, number>(), index: number[] = [], positions: number[] = [], normals: number[] = [];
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
            return {source: built.mesh, shape: geometry(new Float32Array(positions), normals, index)};
        }
        function outline(key: string | null) {
            if (key === outlined) return;
            for (const {twins, own} of outlineMeshes) { for (const twin of twins) root.remove(twin); own?.dispose(); }
            outlineMeshes = []; outlined = key;
            if (!key) return;
            if (key.startsWith("piece:")) { const piece = pieceShape(key); if (piece) outlineBy(piece.source, piece.shape, true); return; }
            if (!/^(body|beyond):/.test(key)) return;
            root.traverse(child => { if (child.userData.key === key && (child as Mesh3).isMesh) outlineBy(child as Mesh3, (child as Mesh3).geometry, false); });
        }

        // ------------------------------------------------------------------ the camera and drawing
        const mvp = new THREE.Matrix4(), size = new THREE.Vector2();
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
            shared.stipple.value = [1, next.pxm, next.vexag, o.stipple.px]; shared.dots.value = [o.dotted.px, o.dotted.spacing, next.pxm];
            root.scale.set(1, 1, next.vexag);
        }
        function redraw() {
            if (!frame) return;
            renderer.getSize(size);
            if (size.x !== frame.width || size.y !== frame.height) renderer.setSize(frame.width, frame.height, false);
            syncGround(); syncBodies(); syncOverlays();
            holeParts.forEach((part, i) => { for (const mesh of part.meshes) mesh.visible = holeShown.has(i); });
            for (const line of boundary) line.visible = boundaryShown;
            for (const {source, twins} of outlineMeshes) for (const twin of twins) twin.visible = source.visible;
            renderer.render(scene, camera);
        }

        // ------------------------------------------------------------------ picking
        const raycaster = new THREE.Raycaster(), pointer = new THREE.Vector2();
        raycaster.firstHitOnly = true;
        // A point in the scene's coordinates on the screen: its pixel across and down the canvas
        // and its distance in front of the eye.
        function screen(p: ArrayLike<number>, width: number, height: number) {
            const e = mvp.elements, x = p[0] - O[0], y = p[1] - O[1], z = (p[2] - O[2]) * (frame?.vexag ?? 1);
            const w = e[3] * x + e[7] * y + e[11] * z + e[15];
            if (w <= 1e-6) return null;
            return [((e[0] * x + e[4] * y + e[8] * z + e[12]) / w * 0.5 + 0.5) * width, (0.5 - (e[1] * x + e[5] * y + e[9] * z + e[13]) / w * 0.5) * height, w];
        }
        // The hole trace or outline nearest the pointer within reach of it, and the point on it.
        function nearestTrace(px: number, py: number, width: number, height: number, accept?: (key: string) => boolean) {
            let best: ScenePick | null = null, distance = Infinity;
            const consider = (key: string, path: Vec3[], half: (metre: number) => number) => {
                if (accept && !accept(key)) return;
                let previous = screen(path[0], width, height);
                for (let k = 1; k < path.length; k++) {
                    const next = screen(path[k], width, height);
                    if (previous && next) {
                        const dx = next[0] - previous[0], dy = next[1] - previous[1], L2 = dx * dx + dy * dy;
                        const t = L2 > 0 ? Math.max(0, Math.min(1, ((px - previous[0]) * dx + (py - previous[1]) * dy) / L2)) : 0;
                        const d = Math.hypot(px - previous[0] - t * dx, py - previous[1] - t * dy), metre = (previous[2] + t * (next[2] - previous[2])) * (frame?.pxm ?? 0);
                        if (d <= PICK_PX + half(metre) && d < distance) {
                            const a = path[k - 1], b = path[k];
                            distance = d; best = {key, triangle: -1, point: [a[0] + t * (b[0] - a[0]) - O[0], a[1] + t * (b[1] - a[1]) - O[1], a[2] + t * (b[2] - a[2]) - O[2]]};
                        }
                    }
                    previous = next;
                }
            };
            holeParts.forEach((part, i) => { if (holeShown.has(i)) consider(`hole:${i}`, part.path, part.half); });
            overlays.forEach((built, oi) => {
                if (!overlayShown.has(oi) || !Array.isArray(built)) return;
                const ov = S.overlays![oi], half = overlayHalf(ov), least = ov.line_style === "dotted" ? o.dotted.px / 2 : 0;
                ringPaths.forEach((path, key) => { if (key.startsWith(`overlay:${oi}:`)) consider(key, path, metre => Math.max(half / Math.max(metre, 1e-9), least)); });
            });
            return best;
        }
        function surfaces(accept?: (key: string) => boolean) {
            const found: Mesh3[] = [];
            root.updateMatrixWorld();
            root.traverseVisible(child => {
                const key = child.userData.key as string | undefined, mesh = child as Mesh3;
                if (!pickable(key) || !mesh.isMesh || child.renderOrder === ORDER.groundOver || (accept && !accept(key!))) return;
                found.push(mesh);
            });
            return found;
        }
        // What is drawn under a point on the screen, nearest the eye: a hole's trace or an outline
        // within reach of it first, as the page's picking puts them first, then the surfaces.
        function pick(x: number, y: number, accept?: (key: string) => boolean): ScenePick | null {
            if (!frame) return null;
            const rect = canvas.getBoundingClientRect();
            if (x < rect.left || y < rect.top || x >= rect.right || y >= rect.bottom) return null;
            const px = x - rect.left, py = y - rect.top;
            const trace = nearestTrace(px, py, rect.width, rect.height, accept);
            if (trace) return trace;
            pointer.set(px / rect.width * 2 - 1, 1 - py / rect.height * 2);
            raycaster.setFromCamera(pointer, camera);
            const candidates = surfaces(accept);
            for (const mesh of candidates) if (!mesh.geometry.boundsTree) mesh.geometry.computeBoundsTree();
            const hit = raycaster.intersectObjects(candidates, false)[0];
            if (!hit) return null;
            return {key: hit.object.userData.key as string, triangle: hit.faceIndex ?? -1, point: [hit.point.x, hit.point.y, hit.point.z / frame.vexag]};
        }
        // Each shown surface's bounding volume hierarchy, built one surface a task after a frame,
        // so the first pick need not wait for it.
        function prepareBounds() {
            const pending = surfaces().map(mesh => mesh.geometry).filter(shape => !shape.boundsTree);
            const next = () => { const shape = pending.shift(); if (!shape) return; if (!shape.boundsTree) shape.computeBoundsTree(); setTimeout(next, 0); };
            setTimeout(next, 0);
        }

        return {
            name: "three" as const, show, reshape, pick, setCamera, redraw, outline, prepareBounds,
            /** Loads still in flight: images, geometry and rings in files beside the page. */
            pending: () => loading,
            /** What the last frame drew and what is on the graphics card, for measuring. */
            stats: () => ({calls: renderer.info.render.calls, triangles: renderer.info.render.triangles, geometries: renderer.info.memory.geometries, textures: renderer.info.memory.textures, programs: renderer.info.programs?.length ?? 0}),
            outlined: () => outlined,
        } satisfies SceneEngineApi & Record<string, unknown>;
    }
    return {context, create};
})();
