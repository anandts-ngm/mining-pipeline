// scene_page.js is generated from scene_page.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The page's start-up: the scene drawn by three.js (SceneThree), the layer panel, the legend, the
   toolbar and its tools. It runs last, after the scripts that define SceneI18n, SceneTools,
   SceneInspection, SceneCamera, SceneShading, SceneMinimap, SceneToolbar, ScenePanels,
   SceneDrillLogs, SceneAssets, SceneSite and SceneThree. */
(function () {
    // The text of the page's data element ``id`` and of the elements continuing it: the page cuts
    // its data into parts, in page order, so its load bar can count them (scene_browser.render_scene_html).
    function embedded(id) { return [document.getElementById(id), ...document.querySelectorAll(`script[data-continues="${id}"]`)].map(part => part.textContent).join(''); }
    const S = JSON.parse(embedded('scene'));
    const drillLogData = JSON.parse(embedded('drill-log-data'));
    const drillStyle = JSON.parse(document.getElementById('drillhole-style').textContent);
    const sceneStyle = JSON.parse(document.getElementById('scene-style').textContent);
    const localHole = S.coordinate_mode === 'local_hole';
    const ipOnly = S.method === 'ip';
    SceneI18n.configure(S);
    const say = SceneI18n.t, format = SceneI18n.format, letter = SceneI18n.letter, escapeHTML = SceneI18n.escapeHTML;
    function nameThePage() { document.documentElement.lang = SceneI18n.language; document.title = say(localHole ? 'Illustrative local hole log' : (S.title || (ipOnly ? 'DC/IP inversion 3-D scene' : 'Magnetic inversion 3-D scene'))); }
    nameThePage();
    // three.js draws the view on the page's canvas with the WebGL 2 context it asks for
    // (SceneThree.context), and reads each layer's geometry itself the first time it draws it: the
    // page builds none.
    const canvas = document.getElementById('c');
    const offered = SceneThree.context(canvas);
    let inspector = null, sceneRevision = 0;
    // A browser that gives no WebGL 2 (Safari and iOS before 15, or one with WebGL switched off)
    // draws no view: the page says so and stops here, before anything uses the context. The notice
    // is marked, so the site's check before publishing knows it in either language.
    if (!offered) {
        const warning = document.getElementById('warn');
        warning.hidden = false;
        warning.dataset.missing = 'webgl2';
        warning.textContent = say('This view needs WebGL 2, which this browser does not offer. Open it in a current Chrome, Edge, Firefox or Safari.');
        return;
    }
    // The page reads its surfaces with meshoptimizer's decoder (THREE.MeshoptDecoder), whose
    // WebAssembly compiles as the page opens, in a millisecond or two; three.js installs each surface
    // once it is ready (ThreeEngineOptions.decoderReady). A browser with WebAssembly switched off
    // (Apple's Lockdown Mode switches it off) cannot read them, and likewise draws no view.
    const noWebAssembly = () => { const warning = document.getElementById('warn'); warning.hidden = false; warning.dataset.missing = 'webassembly'; warning.textContent = say('This view needs WebAssembly, which this browser has switched off (Lockdown Mode on an iPhone, iPad or Mac does). Open it where WebAssembly is on.'); };
    if (!THREE.MeshoptDecoder.supported) {
        noWebAssembly();
        return;
    }
    let decoding = false;
    const decoderReady = THREE.MeshoptDecoder.ready.then(() => { decoding = true; }, error => { noWebAssembly(); throw error; });
    const context = offered;
    let contextLost = false, applyingRestoredState = false, switchingArea = false;
    // A page reloaded after a lost graphics context finds its state under its address without the
    // part after # (which follows the view as a link to it, SceneLink).
    const restoreKey = 'mining-pipeline.scene.restore:' + window.location.href.split('#')[0];
    let restoredState = null;
    // Told after each frame, so the page's address follows the view (SceneLink); set once the
    // link has been read.
    let linkChanged = null;
    try {
        const saved = sessionStorage.getItem(restoreKey);
        sessionStorage.removeItem(restoreKey);
        if (saved) {
            const state = JSON.parse(saved);
            if (state.run_id === S.run_id && state.project === S.project)
                restoredState = state;
        }
    }
    catch { }
    const b64bytes = SceneAssets.bytes;
    function b64f(s) { return new Float32Array(b64bytes(s).buffer); }
    // A mesh's triangle indices, in meshoptimizer's triangle codec (scientific_scene.compressed_surface).
    function meshFaces(record) {
        const out = new Uint32Array(record.triangle_count * 3);
        THREE.MeshoptDecoder.decodeIndexBuffer(new Uint8Array(out.buffer), out.length, 4, b64bytes(record.faces));
        return out;
    }
    const O = S.origin;
    const B = S.bounds;
    const span = S.view_span_m || Math.max(B.emax - B.emin, B.nmax - B.nmin, 1);
    // Turning keeps the camera above the terrain (groundUnder), wherever the terrain grid reaches.
    const camera = SceneCamera.create(span, (x, y) => groundUnder(x, y));
    const cameraActions = [];
    for (const method of ['rotate', 'pan', 'zoom', 'reset']) {
        const operation = camera[method];
        camera[method] = (...args) => { if (method === 'reset')
            cameraActions.length = 0;
        else
            cameraActions.push([method, args]); return operation(...args); };
    }
    // The ground opacity control is the opacity of the whole ground, the grey relief and the geology
    // filled on it alike: at 1, where the page opens, the ground is opaque wherever nothing lies
    // beneath it; lower, it is drawn see-through at that opacity; at 0 it is not drawn, so what lies
    // beneath it shows whole. Over what lies beneath the ground the ground is see-through at every
    // opacity: it is drawn there at the view's ground opacity over solids times the ground opacity
    // (groundOverSolids).
    let vexag = 1.0, groundOpacity = 1.0, bodyAlpha = 1.0;
    const visible = {};
    const groundOverSolids = S.ground_opacity_over_solids ?? 0.4;
    // How opaque a body's cells beyond its model's depth of investigation, and a shell's certain
    // core or widest extent, are drawn (scene_three), which the legend's swatches and the notes say.
    const FAINT_BEYOND = S.faint?.beyond_doi ?? 0.3, FAINT_ENSEMBLE = S.faint?.ensemble ?? 0.35;
    /** A colour's red, green and blue as whole numbers to 255, and as CSS. */
    const rgb = (colour) => colour.map(v => Math.round(v * 255)), css = (colour) => `rgb(${rgb(colour).join(',')})`;
    /** A legend swatch's CSS background: the colour, striped in a darker shade for a striped shell. */
    function swatchBackground(c, striped) {
        const fill = `rgb(${c[0]},${c[1]},${c[2]})`, dark = `rgb(${Math.round(c[0] * 0.55)},${Math.round(c[1] * 0.55)},${Math.round(c[2] * 0.55)})`;
        return striped ? `repeating-linear-gradient(135deg,${fill} 0 3px,${dark} 3px 5px)` : fill;
    }
    /** A legend swatch of a line as the view draws it on the ground, in ``colour``: solid, dashed
        (the sub-areas' outlines), ticked across (an IP line's stations) or stepped (a section's line
        of the depth of investigation). A dark line is drawn on a chip of light ground, as it lies on
        the grey relief, since the panel's own dark ground would hide it; a light one, which the view
        cases in a dark rim, on the panel itself (SceneLines.dark). The snapshot draws the same kinds
        (SceneSnapshot). */
    function lineSwatch(colour, kind) { return `<span class="sw line ${kind}${SceneLines.dark(colour) ? ' chip' : ''}" style="--dash:${css(colour)}"></span>`; }
    /** A legend swatch of the icon ``name`` (SceneIcons) in the panel's muted text colour, which the
        snapshot draws from the same path (SceneSnapshot). */
    function iconSwatch(name) { return `<span class="sw icon" data-icon="${name}" style="--icon-image:${escapeHTML(SceneIcons.image(name, '#000'))}"></span>`; }
    // Every drill hole is named when the page opens, the historical ones as the holes of 2026; the
    // label placer leaves out a name that finds no room (SceneLabels.place).
    let showGround = true, showDepths = false, showBoundary = true, labelHistorical = true;
    // A deposit body is filled in the colour of the quantity it was found in (its record's colour,
    // color_ramps.BODY_FILL_COLOURS), so its hue says what was measured, as a shell's does; its
    // leading deposit model's colour is the dot on its label and in the legend and the layer tree.
    // This switch, under Display and on when the page opens (the owner's request of 9 December
    // 2026), fills it in that model's colour instead.
    let colourByModel = true;
    // The page opens naming only the deposit bodies that glow, one too weak to glow named while the
    // pointer is over it or its details are open (the owner's decision of 17 December 2026, as asked
    // on 9 December; from 14 December every body was named at opening, and a view of a hundred weak
    // magnetic bodies was then more names than ground). This switch, under Display, names every body
    // shown, whatever its support ratio.
    let labelEverything = false;
    // Every shell and body is drawn as the surface where its model's values cross its level between
    // the cell centres, nothing smoothed; this switch, under Display and off when the page opens,
    // draws each as its model's cells as inverted instead (the owner's decision of 10 December 2026).
    let bodiesAsBlocks = false;
    // The ground is the terrain, drawn in the scene style's relief (color_ramps.RELIEF_COLOUR), a
    // neutral earth grey, lit from the north-west at 45 degrees as a hillshade is (GROUND_SUN), down
    // to GROUND_SHADOW of it on a slope turned away.
    const GROUND_SHADOW = 0.3, GROUND_SUN = [-0.5, 0.5, Math.SQRT1_2];
    // A deposit-hypothesis body glows (its strength, glowOf) in one white whatever its colour
    // (color_ramps.DEPOSIT_GLOW_COLOUR), so the glow says only how strong its evidence is: lit and
    // shaded as every body is, so its shape reads and it does not lie flat over the scene like a
    // sticker, and whiter toward its silhouette, the more so the stronger it glows (scene_three).
    // Its halo is the body again, pushed out along its normals by HALO_PX pixels and added to the
    // picture in the same white, its front faces only: a band of light round the body, as bright as
    // its glow up to HALO_ALPHA, soft at its outer edge (haloFade). HALO_FADE_PX is how many pixels
    // inward from that edge the halo comes to its full white.
    const HALO_PX = 16, HALO_ALPHA = 0.7, HALO_FADE_PX = 12;
    // How much of its white a halo adds at a point: none at the halo's own silhouette, all of it
    // HALO_FADE_PX pixels inside, whatever the body's size on the screen. The distance from that
    // silhouette is read from the cosine between the halo's surface and the line of sight (toward):
    // near a silhouette the cosine grows as the square root of the distance, so the distance is the
    // cosine over twice its change per pixel (its screen-space derivatives). A halo faded by the
    // cosine alone grows faint round a body large on the screen, whose ring lies where its cosine is
    // small: round a sphere 200 pixels across, a ring 12 pixels wide faded by the cosine to the power
    // 1.2 adds at most two fifths of its white, at the body's edge.
    const HALO_FADE_GLSL = `float haloFade(float toward){float slope=length(vec2(dFdx(toward),dFdy(toward)));return smoothstep(0.,${HALO_FADE_PX.toFixed(1)},.5*toward/max(slope,1e-5));}`;
    // A sample marker (marker.x its layer's smallest circumradius in metres, 0 for any other mesh)
    // carries its offset from its own centre as its normal, so its length is the marker's circumradius
    // and the marker's ground point lies a third of it below the centre. Far off, the marker grows
    // about that ground point until the layer's smallest marker is marker.y pixels across, every
    // marker of the layer by the same factor so a marker above its fence stays the larger; close up
    // it is drawn at its own size. At its own size a marker is a pixel or less in a licence-wide view.
    const MARKER_GLSL = `uniform vec2 marker;vec3 markerPlace(vec3 q,vec3 n,float ve){if(marker.x<=0.)return q;float r=length(n);vec3 b=q-vec3(n.x,n.y,(n.z+r/3.)*ve);
 return b+(q-b)*max(1.,.5*marker.y*max(length(eye-b),1e-6)*pxm/marker.x);}`;
    // The ground is not drawn over a trench, so its channel shows open (trenchCut). Each trench
    // shown lays its footprint's legs, each a centre-line from a to b and half the trench's width,
    // in cutSegs, one leg a row of five numbers (a.x, a.y, b.x, b.y and the half width, each in
    // centimetres from the grid's corner cutGrid.xy, held in a texel's red, green and blue as one
    // 24-bit whole number, so no float texture is needed). The grid of cutGrid.z-metre cells over
    // the legs (cutCells, cutSize.xy cells) holds in each cell where its legs' numbers start in
    // cutList and how many there are, so a ground fragment tests only the legs near it. A leg is a
    // rectangle with square ends; a fragment inside one is left out. At most CUT_LEGS legs reach a
    // cell; cutGrid.w is 0 where no trench is shown.
    const CUT_LEGS = 64;
    // The cut reads its textures at their one level (cutTexel: textureLod at level 0). Read with
    // texture inside the loop over the legs, a texel needs the screen derivatives of its
    // coordinates, which a loop that may stop early cannot give, so Direct3D's shader compiler (under
    // ANGLE, as Chrome and Edge draw on Windows) unrolls the loop and every ground fragment reads every
    // leg's texels: on the Intel UHD of the owner's laptop that was two thirds of a frame at Zuun (65
    // ms, 23 ms at level 0). The textures are nearest-filtered with one level, so either read gives
    // the same texel and the same picture.
    const TRENCH_CUT_GLSL = `#define cutTexel(t,p) textureLod(t,p,0.)
uniform sampler2D cutCells;uniform sampler2D cutList;uniform sampler2D cutSegs;uniform vec4 cutGrid;uniform vec4 cutSize;uniform float cutRows;
float cutNumber(vec4 t){t=floor(t*255.+.5);return t.r*65536.+t.g*256.+t.b;}
bool inCut(vec2 w){if(cutGrid.w<.5)return false;vec2 c=floor((w-cutGrid.xy)/cutGrid.z);
 if(c.x<0.||c.y<0.||c.x>=cutSize.x||c.y>=cutSize.y)return false;
 vec4 cell=cutTexel(cutCells,(c+.5)/cutSize.xy);float count=floor(cell.a*255.+.5),first=cutNumber(cell);
 for(int k=0;k<${CUT_LEGS};k++){if(float(k)>=count)break;float i=first+float(k);
  float s=cutNumber(cutTexel(cutList,(vec2(mod(i,cutSize.z),floor(i/cutSize.z))+.5)/cutSize.zw)),row=(s+.5)/cutRows;
  vec2 a=vec2(cutNumber(cutTexel(cutSegs,vec2(.1,row))),cutNumber(cutTexel(cutSegs,vec2(.3,row))))/100.+cutGrid.xy;
  vec2 b=vec2(cutNumber(cutTexel(cutSegs,vec2(.5,row))),cutNumber(cutTexel(cutSegs,vec2(.7,row))))/100.+cutGrid.xy;
  float h=cutNumber(cutTexel(cutSegs,vec2(.9,row)))/100.;vec2 ab=b-a;float l2=dot(ab,ab),t=l2>0.?dot(w-a,ab)/l2:0.;
  if(t<0.||t>1.)continue;vec2 d=w-(a+ab*t);if(dot(d,d)<=h*h)return true;}
 return false;}`;
    let clip = { mode: 0 };
    // The frame lines' colours and opacities (scene_three draws them).
    const FRAME_LINES = { grid: { colour: [0.55, 0.72, 0.88], alpha: 0.5 }, floor: { colour: [0.90, 0.72, 0.55], alpha: 0.35 },
        droppers: { colour: [1.0, 0.88, 0.54], alpha: 0.95 } };
    // A mesh's world positions, in meshoptimizer's vertex codec, each vertex as it is stored: 16-bit
    // steps within its bounding box and two bytes of zeros (quantized_uint16, each axis's step at
    // most 5 cm, scientific_scene.encode_display_surface), or float32 offsets from a float64 origin
    // (local_float32), or absolute float32 (views written before either).
    function surfaceVertices(record) {
        const n = record.vertex_count, quantized = record.encoding === 'quantized_uint16', raw = new Uint8Array(n * (quantized ? 8 : 12)), out = new Float64Array(n * 3);
        THREE.MeshoptDecoder.decodeVertexBuffer(raw, n, quantized ? 8 : 12, b64bytes(record.vertices));
        if (quantized) {
            const steps = new Uint16Array(raw.buffer), o = record.quantization_origin_m, s = record.quantization_step_m;
            for (let i = 0; i < n; i++)
                for (let k = 0; k < 3; k++)
                    out[i * 3 + k] = o[k] + steps[i * 4 + k] * s[k];
            return out;
        }
        const local = new Float32Array(raw.buffer), o = record.encoding === 'local_float32' ? record.render_origin_m : [0, 0, 0];
        for (let i = 0; i < n * 3; i++)
            out[i] = local[i] + o[i % 3];
        return out;
    }
    const meshes = [];
    // The drill runs' modelled fault surfaces: solid, toggled each. three.js reads a surface's
    // geometry itself as it first draws it; the page keeps its name and colour, and its box is read
    // the first time its row's zoom asks for it (layerPoints).
    const geoMeshes = [];
    const geoVisible = [];
    (S.geology || []).forEach((gd, i) => { geoMeshes.push({ name: gd.name, colour: gd.colour, bounds: null }); geoVisible[i] = gd.visible_default !== false; });
    // three.js reads a body's cells (its record's cell_mask) the first time it is shown, and tells the
    // page their box and the cells (installed).
    S.bodies.forEach((bd, i) => {
        meshes.push({ name: bd.name, colour: bd.deposit ? depositFill(i) : bd.colour, deposit: !!bd.deposit, bounds: null, geometry: 'idle', stripes: bd.pattern === 'stripes' });
        visible[i] = bd.visible_default !== false;
    });
    // A shell's certain core and widest extent (its record's certainty, where its model holds its
    // sensitivity ensemble) are layers of their own, each listed under its shell and drawn
    // see-through over it (scene_three, the scene's faint.ensemble), so the shell shows through.
    const nodeIndex = new Map(S.bodies.map((bd, i) => [bd.node_id, i]));
    const certaintyOf = S.bodies.map(bd => bd.certainty_of != null ? nodeIndex.get(bd.certainty_of) ?? -1 : -1);
    const CERTAINTY_ROWS = { core: 'Its certain core: every member draws it', widest: 'Its widest extent: any member draws it' };
    const isCoincidence = (i) => S.bodies[i].quantity === 'coincidence';
    const isDeposit = (i) => !!S.bodies[i].deposit;
    // The evidence row of the bodies that do not glow, their factor below the lowest band's bound
    // (SceneGlossary.bands fills it).
    const EVIDENCE_NONE = 'below {0}: no glow';
    // How strongly a deposit-hypothesis body glows, by the band its leading deposit model's weighted support
    // ratio against barren ground falls in whatever its run ranks first (scene_deposits.GLOW_RULE,
    // deposit_bands.glow_band, Kass and Raftery's 1995 categories as a convention): faint for positive evidence, bright for
    // strong, brightest for very strong. Below 3 a body is drawn matte, as a shell is. A page written
    // before 30 November 2026 records no glow band, and glows by its evidence, barren ground first
    // not at all.
    const GLOW = { positive: 0.35, strong: 0.7, 'very strong': 1 };
    /** A legend swatch of the white glow of the band ``band``: a dark chip lit by the glow as
        strongly as a body of that band glows ('none' for a body too weak to glow, unlit). */
    function glowSwatch(band) { return `<span class="sw${band === 'none' ? '' : ' glow'}" style="background:#3a3d42;--glow:rgba(${rgb(sceneStyle.glow).join(',')},${band === 'none' ? 0 : GLOW[band]})"></span>`; }
    function glowOf(i) { const deposit = S.bodies[i].deposit; return deposit && !ghostBody(i) ? GLOW[deposit.glow ?? deposit.evidence ?? ''] ?? 0 : 0; }
    // A deposit body's leading deposit model's colour, null on a page written before the bodies were
    // filled by their quantity (7 December 2026), whose bodies are filled in it already.
    // The deposit bodies whose labels would read the same as another's, which are labelled with
    // their names too (SceneInspection.namedDeposits); the same in either language.
    const namedDeposits = SceneInspection.namedDeposits(S.bodies.map(bd => bd.deposit));
    function modelColour(i) { return SceneInspection.hexColour(S.bodies[i].deposit?.model_colour); }
    // A deposit body's fill: its quantity's colour, or its model's while the reader asks for it.
    function depositFill(i) { return colourByModel && modelColour(i) || S.bodies[i].colour; }
    // A hole's stretch inside a body takes the body's fill too. three.js holds each stretch's colour
    // array as its shader's value, so the array is refilled in place rather than replaced.
    function recolourDeposits() {
        meshes.forEach((m, i) => { if (S.bodies[i].deposit)
            m.colour = depositFill(i); });
        for (const x of crossings)
            if (x.mesh)
                x.mesh.colour.splice(0, 3, ...depositFill(x.body));
    }
    const FILL_NAMES = SceneInspection.FILL_NAMES;
    // Nothing is drawn see-through but by the reader's choice (the owner's decision of 3 December
    // 2026): every body and shell, the deposit bodies and coincidence volumes among them, takes the
    // opacity of bodies and shells (the owner's request of 9 December 2026, where the deposit bodies
    // and coincidences were solid whatever it was), the ground the ground opacity, and isolating a
    // layer ghosts the others. A glowing body glows at any opacity.
    // Bodies of one inversion share faces. As blocks each is the outer faces of its model's cells, so
    // two levels of a model meet on one cell face wherever a cell lies at the edge of both, its
    // chargeable classes split its chargeable-threshold cells, a certain core and a widest extent lie
    // on their shell's cells, and a deposit-hypothesis body is a piece of a shell of its inversion. As
    // surfaces they meet where each closes on the same cell face, where a mask blanks the next cell
    // (the ground, the core depth, the footprint), and a deposit-hypothesis body contoured at its
    // shell's level is its shell's surface about its cells. Drawn at
    // one depth, such faces took their colours pixel by pixel from whichever won the depth test, a
    // speckle that changed as the camera moved (z-fighting). The bodies of an inversion are ranked
    // (BODY_RANK): a higher level over a lower, a chargeable class over the threshold cells it splits,
    // a certain core over its shell and the shell over its widest extent, and a deposit-hypothesis
    // body over every shell, so that where it lies on its shell's faces the body shows; the ground
    // drawn over what lies beneath it ranks above them all (GROUND_RANK), so a body whose top lies on
    // the ground is tinted alike. Each body is drawn a little farther from the
    // camera by how far it ranks below the ground (a polygon offset, scene_three behind, so a face
    // moves in depth only, by a few steps of the depth buffer, never on the screen). Pushed back
    // rather than pulled forward, no body covers the lines drawn over it: its outline, the holes and
    // the lines on the ground.
    const CLASS_QUANTITIES = new Set(['chargeable_conductive', 'chargeable_resistive']);
    const CERTAINTY_ORDER = { widest: 0, core: 2 };
    const BODY_RANK = (() => {
        const rank = S.bodies.map(() => 0), scopes = new Map();
        S.bodies.forEach((bd, i) => { if (bd.deposit)
            return; const scope = bd.scope || ''; if (!scopes.has(scope))
            scopes.set(scope, []); scopes.get(scope).push(i); });
        const key = (i) => {
            const bd = S.bodies[i], quantity = String(bd.quantity || '');
            return [CLASS_QUANTITIES.has(quantity) ? 1 : 0, quantity, Number.isFinite(Number(bd.level)) ? Number(bd.level) : 0, CERTAINTY_ORDER[bd.certainty || ''] ?? 1];
        };
        scopes.forEach(members => { members.map(i => ({ i, k: key(i) })).sort((a, b) => a.k[0] - b.k[0] || (a.k[1] < b.k[1] ? -1 : a.k[1] > b.k[1] ? 1 : 0) || a.k[2] - b.k[2] || a.k[3] - b.k[3] || a.i - b.i).forEach(({ i }, k) => { rank[i] = k + 1; }); });
        const deposits = Math.max(0, ...rank) + 1;
        S.bodies.forEach((bd, i) => { if (bd.deposit)
            rank[i] = deposits; });
        return rank;
    })();
    const GROUND_RANK = Math.max(0, ...BODY_RANK) + 1;
    // A body's opacity: the opacity of bodies and shells under Display times its own, which its row
    // in the tree sets (layerAlpha).
    const layerAlpha = {};
    function bodyOpacity(i) { return bodyAlpha * (layerAlpha[i] ?? 1); }
    // Isolating a shell (its certainty shells with it) or a geological surface draws every other
    // shell and surface shown as a faint ghost, GHOST_ALPHA opaque: in the see-through pass, after
    // the solid ones and writing no depth, so it never hides the one isolated, and never
    // picked. Sections, holes, outlines on the ground and labels stay as they are.
    const GHOST_ALPHA = 0.12;
    let isolated = null;
    // The body in focus and where the camera was before (focusOn).
    let focused = null;
    const ownerOf = (i) => certaintyOf[i] >= 0 ? certaintyOf[i] : i;
    function ghostBody(i) { return !!isolated && !(isolated.kind === 'body' && ownerOf(i) === isolated.index); }
    function ghostGeology(i) { return !!isolated && !(isolated.kind === 'geology' && i === isolated.index); }
    function isolate(kind, index) { isolated = { kind, index: kind === 'body' ? ownerOf(index) : index }; isolationChanged(); }
    // Showing all again ends a focus too, where the camera then is.
    function showAll() { if (focused) {
        focused = null;
        three?.focus(null);
    } if (!isolated)
        return; isolated = null; isolationChanged(); }
    function isolationChanged() { renderIsolation(); updateLegend(); if (inspector)
        inspector.refresh(); draw(); }
    // Switching the isolated layer off ends the isolation, so nothing stays ghosted for it.
    function syncIsolation() { if (isolated && !(isolated.kind === 'body' ? visible[isolated.index] : geoVisible[isolated.index])) {
        isolated = null;
        renderIsolation();
        updateLegend();
        if (inspector)
            inspector.refresh();
    } }
    function isolatedName() { if (!isolated)
        return ''; if (isolated.kind === 'geology')
        return geoMeshes[isolated.index].name; const bd = S.bodies[isolated.index]; return shellName(bd) + (scopeWhere(bd) ? ` · ${scopeWhere(bd)}` : ''); }
    function renderIsolation() {
        const bar = document.getElementById('isolation');
        bar.hidden = !isolated;
        hud.querySelectorAll('button[data-row-action="isolate"]').forEach(button => {
            const [kind, index] = (button.dataset.feature || '').split(':');
            button.setAttribute('aria-pressed', String(!!isolated && isolated.kind === (kind === 'body' ? 'body' : 'geology') && isolated.index === (kind === 'body' ? ownerOf(+index) : +index)));
        });
        if (!isolated) {
            bar.replaceChildren();
            return;
        }
        bar.innerHTML = `<span>${escapeHTML(format('Isolated: {0}', isolatedName()))}</span><button type="button" id="show-all">${escapeHTML(say('Show all'))}</button>`;
        document.getElementById('show-all').addEventListener('click', showAll);
    }
    // What a feature's details offer: to isolate a shell or surface, or, while one is, to show all;
    // for a body, to focus on it, or, while focused, to leave.
    function isolationActions(key) {
        const [kind, index] = key.split(':'), i = +index;
        const target = kind === 'body' || kind === 'piece' ? { kind: 'body', index: ownerOf(i) } : kind === 'geology' ? { kind: 'geology', index: i } : null;
        const focus = focused ? [{ label: 'Leave focus', run: leaveFocus }] : target?.kind === 'body' ? [{ label: 'Focus', run: () => focusOn(`body:${target.index}`) }] : [];
        if (target && !(isolated && isolated.kind === target.kind && isolated.index === target.index))
            return [{ label: 'Isolate', run: () => isolate(target.kind, target.index) }, ...(isolated ? [{ label: 'Show all', run: showAll }] : []), ...focus];
        return [...(isolated ? [{ label: 'Show all', run: showAll }] : []), ...focus];
    }
    // Focus on a body: the camera glides over GLIDE_MS to frame it, every other shell and surface
    // fades as when it is isolated, its details open (so it is outlined), and the ground over it is
    // cut open, a disc FOCUS_MARGIN times as wide as its footprint, so it is seen from above as from
    // the side. Esc, or Leave focus, glides back to where the camera was and shows all.
    const FOCUS_MARGIN = 1.3, GLIDE_MS = 260;
    let gliding = 0;
    const poseNow = () => ({ target: camera.target, yaw: camera.yaw, pitch: camera.pitch, distance: camera.distance, shift: camera.shift });
    // Whether the camera glides (Display, Animate camera moves) or moves at once. It glides when the
    // page opens unless the computer asks for reduced motion, which it follows until the reader
    // chooses.
    const reducedMotion = typeof matchMedia === 'function' ? matchMedia('(prefers-reduced-motion: reduce)') : null;
    let cameraMotion = !reducedMotion?.matches, motionChosen = false;
    reducedMotion?.addEventListener('change', () => {
        if (motionChosen)
            return;
        cameraMotion = !reducedMotion.matches;
        const box = document.getElementById('motion');
        if (box)
            box.checked = cameraMotion;
    });
    // A press, the wheel or a key stops a glide where it is, and the reader moves the camera on from
    // there; what the key or press does next may start a glide of its own.
    for (const type of ['pointerdown', 'wheel', 'keydown'])
        window.addEventListener(type, () => { gliding++; }, { capture: true, passive: true });
    function glideTo(to) {
        const from = poseNow(), start = performance.now(), run = ++gliding;
        if (!cameraMotion) {
            camera.place(to);
            draw();
            return;
        }
        // The yaw turns the shorter way round, and the last step puts the camera on ``to`` itself,
        // which the sums of the steps before it may miss by a rounding.
        const turn = Math.atan2(Math.sin(to.yaw - from.yaw), Math.cos(to.yaw - from.yaw));
        const step = () => {
            if (run !== gliding)
                return;
            const t = Math.min(1, (performance.now() - start) / GLIDE_MS), s = t * t * (3 - 2 * t), mix = (a, b) => a + (b - a) * s;
            camera.place(t < 1 ? { target: from.target.map((v, k) => mix(v, to.target[k])), yaw: from.yaw + turn * s, pitch: mix(from.pitch, to.pitch), distance: Math.exp(mix(Math.log(from.distance), Math.log(to.distance))), shift: [mix(from.shift[0], to.shift[0]), mix(from.shift[1], to.shift[1])] } : to);
            draw();
            if (t < 1)
                requestAnimationFrame(step);
        };
        requestAnimationFrame(step);
    }
    function focusOn(key) {
        const points = featurePoints(key), i = +key.split(':')[1];
        if (!points || !points.length)
            return;
        const pose = focused?.pose ?? poseNow();
        focused = { key, pose };
        isolate('body', i);
        if (inspector)
            inspector.inspect(key);
        const lo = [0, 1].map(k => Math.min(...points.map(p => p[k]))), hi = [0, 1].map(k => Math.max(...points.map(p => p[k])));
        threeEngine().focus({ centre: [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2], radius: FOCUS_MARGIN * Math.hypot(hi[0] - lo[0], hi[1] - lo[1]) / 2 });
        const before = poseNow();
        camera.fit([{ points: featureCorners(points), fill: OPENING_FILL }], canvas.clientWidth / Math.max(1, canvas.clientHeight), openArea());
        const to = poseNow();
        camera.place(before);
        glideTo(to);
    }
    function leaveFocus() { if (!focused)
        return; const back = focused.pose; focused = null; threeEngine().focus(null); showAll(); if (inspector)
        inspector.refresh(); glideTo(back); }
    // The layers shown whose geometry is still in its file are loaded once, the first time they are
    // shown (SceneEngineApi.state); a load that failed is tried again once its layer has been switched
    // off and on. The status line under the tree says what is loading or failed.
    const cloudState = (k) => cloudShown[k] ? clouds?.state(k) ?? 'idle' : 'idle';
    function layerLoadStatus() {
        const states = [...[...meshes.filter((_, i) => visible[i]), ...textured.filter(m => texturedVisible[m.toggle])].map(m => m.geometry), ...pictureStates, ...CLOUDS.map((_, k) => cloudState(k))];
        const text = states.includes('error') ? say('A layer switched on could not be loaded or verified. Switch it off and on to retry.') : states.includes('loading') ? say('Loading the layers switched on…') : '';
        const panel = document.getElementById('layer-status');
        if (panel && panel.textContent !== text)
            panel.textContent = text;
        markLoadingRows();
    }
    // Each row of the tree whose layer is switched on and still loading its geometry shows a spinner
    // after its name, and one whose layer could not be loaded shows its name in the danger colour
    // (data-load), as the status line at the tree's foot says for all of them together (the owner's
    // decision of 4 December 2026). This runs as the view is drawn, so the rows are looked at only
    // when some layer's state has changed (loadMarks), or once the tree is built again.
    let loadMarks = '';
    const loadState = (states) => states.includes('error') ? 'error' : states.includes('loading') ? 'loading' : '';
    function markLoadingRows() {
        const marks = [...meshes.map((m, i) => visible[i] ? loadState([m.geometry]) : ''), ...Object.keys(texturedToggles).map(t => texturedVisible[t] ? loadState(texturedToggles[t].map(k => textured[k].geometry)) : ''), ...CLOUDS.map((_, k) => loadState([cloudState(k)]))].join(',');
        if (marks === loadMarks)
            return;
        loadMarks = marks;
        hud.querySelectorAll('input[data-i],input[data-tx],input[data-cloud]').forEach(tick => {
            const row = tick.closest('.layer-row,.row');
            if (!row)
                return;
            const i = tick.dataset.i, toggle = tick.dataset.tx ?? '', cloud = tick.dataset.cloud;
            const state = cloud != null ? loadState([cloudState(+cloud)]) : i != null ? (visible[+i] ? loadState([meshes[+i].geometry]) : '') : (texturedVisible[toggle] ? loadState((texturedToggles[toggle] || []).map(k => textured[k].geometry)) : '');
            if ((row.dataset.load || '') === state)
                return;
            if (state)
                row.dataset.load = state;
            else
                delete row.dataset.load;
            if (state === 'loading')
                row.setAttribute('aria-busy', 'true');
            else
                row.removeAttribute('aria-busy');
        });
    }
    const SZ = S.surface_elevation_m;
    // The ground. With a terrain grid every outline, filled area and grid line follows the real
    // topography, so a body's depth below ground is what the eye measures; without one they fall
    // back to a single flat sheet at the median elevation.
    const TER = S.terrain || null;
    const TZ = TER ? b64f(TER.z) : null;
    function terrainZ(x, y) {
        if (!TER)
            return SZ;
        const e = TER.extent;
        const fx = Math.max(0, Math.min(TER.nx - 1, (x - e[0]) / (e[2] - e[0]) * (TER.nx - 1)));
        const fy = Math.max(0, Math.min(TER.ny - 1, (y - e[1]) / (e[3] - e[1]) * (TER.ny - 1)));
        const x0 = Math.floor(fx), y0 = Math.floor(fy), x1 = Math.min(TER.nx - 1, x0 + 1), y1 = Math.min(TER.ny - 1, y0 + 1);
        const tx = fx - x0, ty = fy - y0;
        const z = (TZ[y0 * TER.nx + x0] * (1 - tx) + TZ[y0 * TER.nx + x1] * tx) * (1 - ty)
            + (TZ[y1 * TER.nx + x0] * (1 - tx) + TZ[y1 * TER.nx + x1] * tx) * ty;
        return isFinite(z) ? z : SZ;
    }
    // The terrain's height at a point as the camera works (scene-relative, displayed metres), or null
    // beyond the terrain grid, where no ground is drawn.
    function groundUnder(x, y) {
        if (!TER)
            return null;
        const e = TER.extent, east = x + O[0], north = y + O[1];
        if (east < e[0] || east > e[2] || north < e[1] || north > e[3])
            return null;
        return (terrainZ(east, north) - O[2]) * vexag;
    }
    // One terrain cell: the step anything drawn on the ground is densified to.
    const TSTEP = TER ? Math.max((TER.extent[2] - TER.extent[0]) / (TER.nx - 1), (TER.extent[3] - TER.extent[1]) / (TER.ny - 1)) : 0;
    // The ground mesh's grid: its nodes, where they lie and which of its cells are drawn, what the
    // page reads the ground's height by; and its nodes and their normals (groundNodes), what three.js
    // draws the ground from the first time it draws it.
    const terrainX = (t, c) => t.extent[0] + (t.extent[2] - t.extent[0]) * c / (t.nx - 1), terrainY = (t, r) => t.extent[1] + (t.extent[3] - t.extent[1]) * r / (t.ny - 1);
    const GRID = TER ? terrainGrid(TER) : null;
    function terrainGrid(t) {
        const nx = t.nx, ny = t.ny;
        // A cell is drawn only where the terrain covers every node in it.
        const fallback = t.display_fallback, supported = new Uint8Array((nx - 1) * (ny - 1));
        for (let j = 0; j < ny - 1; j++)
            for (let i = 0; i < nx - 1; i++)
                supported[j * (nx - 1) + i] = fallback && (fallback[j * nx + i] || fallback[j * nx + i + 1] || fallback[(j + 1) * nx + i] || fallback[(j + 1) * nx + i + 1]) ? 0 : 1;
        return { x: Array.from({ length: nx }, (_, c) => terrainX(t, c)), y: Array.from({ length: ny }, (_, r) => terrainY(t, r)), nx, ny, supported };
    }
    // The ground as drawn at a point (east, north), not as the terrain raster holds it: the height of
    // the triangle of the terrain grid the ground is drawn with there (SceneThree.groundTriangle),
    // whether that cell is drawn, and whether a node it is read from was filled for display or read
    // between the DEM's cells. A collar keeps its recorded elevation and its details set this beside
    // it, so a reader sees how far the picture stands from the record rather than infers a clearance
    // from it; null beyond the grid.
    function drawnGroundAt(east, north) {
        if (!TER || !GRID || !TZ)
            return null;
        const e = TER.extent, nx = TER.nx, ny = TER.ny;
        const fx = (east - e[0]) / (e[2] - e[0]) * (nx - 1), fy = (north - e[1]) / (e[3] - e[1]) * (ny - 1);
        if (!(fx >= 0 && fx <= nx - 1 && fy >= 0 && fy <= ny - 1))
            return null;
        const i = Math.min(Math.floor(fx), nx - 2), j = Math.min(Math.floor(fy), ny - 2), w = SceneThree.groundTriangle(fx - i, fy - j);
        const nodes = [j * nx + i, j * nx + i + 1, (j + 1) * nx + i, (j + 1) * nx + i + 1], used = nodes.filter((_, q) => w[q] > 0);
        let z = 0;
        for (let q = 0; q < 4; q++)
            if (w[q])
                z += w[q] * TZ[nodes[q]];
        const any = (flags) => !!flags && used.some(k => flags[k]);
        return { z, drawn: !!GRID.supported[j * (nx - 1) + i], filled: any(TER.display_fallback), interpolated: any(TER.derived_interpolated) };
    }
    function groundNodes(g) {
        const t = TER, { nx, ny } = g;
        const X = (c) => g.x[c], Y = (r) => g.y[r], Z = (c, r) => TZ[r * nx + c];
        const v = new Float64Array(nx * ny * 3), normal = new Float32Array(nx * ny * 3);
        for (let r = 0; r < ny; r++)
            for (let c = 0; c < nx; c++) {
                const k = (r * nx + c) * 3;
                v[k] = X(c);
                v[k + 1] = Y(r);
                v[k + 2] = Z(c, r);
                // Central differences on the terrain's own nodes, so the relief is shaded at its own cell.
                const c0 = Math.max(0, c - 1), c1 = Math.min(t.nx - 1, c + 1), r0 = Math.max(0, r - 1), r1 = Math.min(t.ny - 1, r + 1);
                const ax = -(Z(c1, r) - Z(c0, r)) / (X(c1) - X(c0)), ay = -(Z(c, r1) - Z(c, r0)) / (Y(r1) - Y(r0)), L = Math.hypot(ax, ay, 1);
                normal[k] = ax / L;
                normal[k + 1] = ay / L;
                normal[k + 2] = 1 / L;
            }
        return { positions: v, normals: normal };
    }
    // The ground is drawn over the cells of the terrain grid the terrain covers; a view without
    // terrain draws none.
    const GROUND_CELLS = GRID ? GRID.supported.reduce((sum, ok) => sum + ok, 0) : 0;
    // The picture laid on the ground, where the view has one and a ground to lay it on
    // (licence_scene.ground_picture): the satellite natural colour, a picture of the ground, not
    // data, listed under Ground and shown when the page opens unless the view says otherwise (the
    // owner's decision of 11 December 2026). Hidden, the ground is the grey relief.
    // The images that may lie on the ground: the satellite picture, a picture of the ground (image
    // kind ``picture``), one at a time, and over it the magnetic grids, data in the magnetics
    // package's colours (licence_scene.magnetic_pictures), each switched on its own and at its own
    // opacity (the owner's decision of 17 December 2026; from 14 December one image of either kind lay
    // on the ground at a time). The page opens on the picture of the ground its writer shows at
    // opening, by the processing standard the satellite picture, else on the grey relief
    // (``pictureChosen`` -1), and with the grid reduced to the pole over it at GRID_OPACITY: the grid
    // the magnetics package reads targets on, each anomaly over its source where the rock is
    // magnetised along today's field, shown with the ground it lies under rather than in its place.
    // GRID_OPACITY is a judgement (the owner's approval of 17 December 2026): enough of the grid to
    // read its highs and lows, enough of the picture beneath to place them; at full opacity a grid's
    // colours are its scale's.
    const PICTURES = GROUND_CELLS > 0 ? (S.surfaces || []).filter(record => record.category === 'ground' && !!record.image) : [];
    const isPhoto = (record) => record.image_kind === 'picture';
    const GRID_OPENING = 'reduced_to_pole', GRID_OPACITY = 0.6;
    const GRID_MIXED = "Drawn at {0}% opacity over the ground, so its colours are mixed with those beneath it; at 100% they are its scale's.";
    let pictureChosen = PICTURES.findIndex(record => isPhoto(record) && record.visible_default), pictureStates = [];
    const gridShown = {}, gridOpacity = {};
    PICTURES.forEach((record, k) => { if (!isPhoto(record)) {
        gridShown[k] = record.quantity === GRID_OPENING;
        gridOpacity[k] = GRID_OPACITY;
    } });
    // Every layer is listed under the sub-area the view assigned it (a shell under the area heading
    // its inversion), or under the licence-wide group ('') where no single area holds it.
    function layerArea(record) { return record?.area || record?.scope_area || ''; }
    // Textured meshes carry their own colours in an image: a section hung below its line, or sample
    // points indexing a colour strip. Each toggles with its group within its area (its toggle), and
    // its image is decoded only while that toggle is on. The legend reads a group across its areas.
    const texturedGroups = {}, texturedToggles = {};
    // How many pixels across a layer's smallest sample marker is drawn at the least (MARKER_GLSL).
    const MARKER_PX = 8;
    // Each vertex's offset from the centre of its marker, four vertices a marker in order: outward, as
    // a normal is, and as long as the marker's circumradius, which MARKER_GLSL grows it by.
    function markerOffsets(v) { const n = new Float32Array(v.length); for (let i = 0; i + 12 <= v.length; i += 12)
        for (let k = 0; k < 3; k++) {
            const c = (v[i + k] + v[i + 3 + k] + v[i + 6 + k] + v[i + 9 + k]) / 4;
            for (let j = 0; j < 12; j += 3)
                n[i + j + k] = v[i + j + k] - c;
        } return n; }
    // A layer whose geometry is in a file beside the page is loaded by three.js the first time it is
    // shown, as a shell's is; the page keeps what its tree, legend and search read.
    const textured = (S.textured || []).map((td, i) => {
        const group = td.group || td.name, area = layerArea(td);
        const m = { name: td.name, group, area, toggle: area ? `${area} / ${group}` : group, index: i, geometry: 'idle', marker: td.marker_radius_m && td.marker_radius_m > 0 ? td.marker_radius_m : 0 };
        (texturedGroups[m.group] = texturedGroups[m.group] || []).push(i);
        (texturedToggles[m.toggle] = texturedToggles[m.toggle] || []).push(i);
        return m;
    });
    const isTrench = (m) => !!S.textured[m.index].trench;
    // A trench a drill calculation proposes: a channel at its design's dimensions in one colour, lit so
    // its walls and floor read apart, never a dug and logged one (proposed_trenches.trench_channels).
    const isProposedTrench = (m) => !!S.textured[m.index].trench?.proposed;
    // The drone point clouds drawn over the dug trenches (SceneClouds), each with the index of its
    // trench among the textured layers. None is shown as the page opens: a cloud is read from its
    // files beside the page when its trench's details are first opened, which shows it, or when its
    // tick under the trench is ticked; the group's tick leaves the clouds alone, so a group switched
    // on reads no cloud.
    const CLOUDS = S.clouds ?? [];
    const cloudTrench = CLOUDS.map(cloud => (S.textured || []).findIndex(t => !!t.trench && !t.trench.proposed && !t.trench.historical && t.trench.id === cloud.trench));
    const cloudShown = CLOUDS.map(() => false), cloudOpened = new Set();
    let clouds = null;
    function syncClouds() {
        if (!clouds && !cloudShown.some(Boolean))
            return;
        clouds ??= SceneClouds.create(threeEngine().layers, CLOUDS, O, decoderReady, () => { layerLoadStatus(); requestDraw(); });
        clouds.sync(new Set(CLOUDS.flatMap((_, k) => cloudShown[k] ? [k] : [])));
    }
    // The clouds whose points are drawn, whose footprints the ground is cut open over.
    const cloudsDrawn = () => CLOUDS.flatMap((_, k) => cloudShown[k] && clouds?.state(k) === 'ready' ? [k] : []);
    // A cloud switched on or off through its tick, as a click would, so the tree, the link and the
    // details follow.
    function switchCloud(k, on) {
        const tick = hud.querySelector(`input[data-cloud="${k}"]`);
        if (tick) {
            if (tick.checked !== on) {
                tick.checked = on;
                tick.dispatchEvent(new Event('change'));
            }
            return;
        }
        cloudShown[k] = on;
        inspector?.refresh();
        draw();
    }
    // What a dug trench's details offer for the cloud drawn over it: a switch showing or hiding it.
    function cloudActions(key) {
        const match = /^trench:(\d+)$/.exec(key);
        if (!match)
            return [];
        return CLOUDS.flatMap((_, k) => cloudTrench[k] === +match[1] ? [{ label: 'Drone point cloud', checked: cloudShown[k], run: () => switchCloud(k, !cloudShown[k]) }] : []);
    }
    // A trench's details opened for the first time show the cloud drawn over it.
    function openCloud() {
        const match = /^trench:(\d+)$/.exec(openFeature() ?? '');
        if (!match)
            return;
        CLOUDS.forEach((_, k) => { if (cloudTrench[k] !== +match[1] || cloudOpened.has(k))
            return; cloudOpened.add(k); if (!cloudShown[k])
            switchCloud(k, true); });
    }
    // Whether the sections are drawn each on its own stretch (their ``stretch_image``), and a 3-D
    // model's section or volume on the model's own (SceneModel.stretch), rather than on the fixed
    // scale of their quantity's shells, the reader's choice in the legend; three.js reads each
    // section's picture again when it changes (ThreeEngineOptions.textured.stretched). They open on
    // their own stretch, as the packages draw them (the owner's requests of 27 October and 8 December
    // 2026): on the shells' scale, 1 to 100 mV/V, a line or a model whose chargeability spans a few
    // mV/V is drawn in nearly one colour and shows none of its structure.
    let sectionStretch = true;
    function setSectionStretch(on) {
        if (on === sectionStretch)
            return;
        const focused = document.activeElement?.id === 'section-stretch';
        sectionStretch = on;
        updateLegend();
        draw();
        if (focused)
            document.getElementById('section-stretch')?.focus();
    }
    const texturedVisible = {};
    Object.keys(texturedToggles).forEach(t => { texturedVisible[t] = texturedToggles[t].some(i => S.textured[i].visible_default !== false); });
    // Ground elevation for anything drawn on the surface; without terrain, the model top.
    const GZ = TER ? terrainZ : function () { return B.zmax; };
    // How far above the ground a label on it stands.
    const LIFT = Math.max(4, span / 700);
    // The height of the ground the page draws at (x, y): the ground mesh's flat triangles, each cell
    // split along its diagonal from its south-west node to its north-east one (scene_three
    // groundShape), not the grid read between its four nodes as terrainZ reads it. On a slope the two
    // differ by more than a rim's lift, so a rim on terrainZ would sink under the ground it outlines.
    // The cell of the sorted node coordinates ``nodes`` that holds ``v``: the last node at or before it.
    function gridCell(nodes, v) { let lo = 0, hi = nodes.length - 2; while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (nodes[mid] <= v)
            lo = mid;
        else
            hi = mid - 1;
    } return Math.max(0, Math.min(nodes.length - 2, lo)); }
    function drawnZ(x, y) {
        if (!GRID)
            return GZ(x, y);
        const gx = GRID.x, gy = GRID.y;
        const i = gridCell(gx, x), j = gridCell(gy, y), tx = Math.max(0, Math.min(1, (x - gx[i]) / (gx[i + 1] - gx[i]))), ty = Math.max(0, Math.min(1, (y - gy[j]) / (gy[j + 1] - gy[j])));
        const sw = terrainZ(gx[i], gy[j]), se = terrainZ(gx[i + 1], gy[j]), nw = terrainZ(gx[i], gy[j + 1]), ne = terrainZ(gx[i + 1], gy[j + 1]);
        return tx >= ty ? sw + tx * (se - sw) + ty * (ne - se) : sw + ty * (nw - sw) + tx * (ne - nw);
    }
    // The points of ``pts`` with every crossing of an edge of the drawn ground's triangles between
    // them, so a line through them on drawnZ follows the ground's every bend: between two crossings
    // the ground is one flat triangle. Within each grid cell the diagonal is crossed where the share
    // of the cell's width and of its height reached are equal.
    function groundSplit(pts) {
        if (!GRID || pts.length < 2)
            return pts.slice();
        const gx = GRID.x, gy = GRID.y, out = [pts[0]];
        const lines = (grid, v0, v1) => { const lo = Math.min(v0, v1), hi = Math.max(v0, v1), out = []; for (let i = gridCell(grid, lo); i < grid.length && grid[i] < hi; i++)
            if (grid[i] > lo)
                out.push(grid[i]); return out; };
        const cell = gridCell;
        for (let k = 1; k < pts.length; k++) {
            const a = pts[k - 1], b = pts[k], dx = b[0] - a[0], dy = b[1] - a[1], at = (t) => [a[0] + dx * t, a[1] + dy * t];
            const ts = [0, 1, ...lines(gx, a[0], b[0]).map(x => (x - a[0]) / dx), ...lines(gy, a[1], b[1]).map(y => (y - a[1]) / dy)].sort((p, q) => p - q);
            const all = [...ts];
            for (let s = 1; s < ts.length; s++) {
                const t0 = ts[s - 1], t1 = ts[s];
                if (t1 - t0 < 1e-9)
                    continue;
                const m = at((t0 + t1) / 2), i = cell(gx, m[0]), j = cell(gy, m[1]);
                const f = (t) => { const p = at(t); return (p[0] - gx[i]) / (gx[i + 1] - gx[i]) - (p[1] - gy[j]) / (gy[j + 1] - gy[j]); }, f0 = f(t0), f1 = f(t1);
                if (f0 * f1 < 0)
                    all.push(t0 + (t1 - t0) * f0 / (f0 - f1));
            }
            all.sort((p, q) => p - q).forEach(t => { if (t > 0)
                out.push(at(t)); });
        }
        return out;
    }
    // A line through ``pts`` laid on the drawn ground, ``lift`` metres above it (every line on the
    // ground SceneLines draws: outlines, the boundary, rims, the slice's edges).
    function onGround(pts, lift) { return groundSplit(pts).map(p => [p[0], p[1], drawnZ(p[0], p[1]) + lift]); }
    // A trench shown is left out of the ground (TRENCH_CUT_GLSL) and outlined around its opening by a
    // rim, a line of one width on the screen, so a trench a few metres across shows at licence scale
    // while its channel shows open close up. Both follow the trenches shown, rebuilt when that changes
    // (trenchCut). RIM_LIFT_M lifts a rim off the ground it outlines.
    const RIM_LIFT_M = 0.5;
    // A trench's own line, which keeps it in sight far off where its cut spans a few pixels, at a
    // survey line's weight in its outline colour: its dug pieces along its line (a proposed trench's
    // ``pieces``, a dug trench's logged stretch, its footprint), a stepped piece ticked across at
    // each of its benches (BENCH_PX long) and each pit a square PIT_PX a side; the stretches dug
    // neither way are gaps. Under it, a sleeve's weight in the body's colour, each stretch where it
    // opens a deposit body (``deposit_crossings``), as a hole's sleeve is drawn through one. Where
    // its channel is cut, line and sleeves give way to it (``far``) once its opening, ``half``
    // metres each side of the line, is wider on the screen than the line: they would cover its floor.
    const BENCH_PX = 9, PIT_PX = 8;
    function trenchLines(trench, colour, key, half) {
        const line = trench.line ?? trench.footprint?.line;
        if (!line || line.length < 2)
            return [];
        const flat = line.map(p => [p[0], p[1], 0]), total = SceneDrillLogs.chainage(flat).at(-1);
        const stretch = (a, b) => { const piece = SceneDrillLogs.along(flat, a, b); return piece ? onGround(piece, RIM_LIFT_M) : null; };
        const point = (m) => { const piece = SceneDrillLogs.along(flat, Math.max(0, m - 0.5), Math.min(total, m + 0.5)); return piece ? onGround([piece[0], piece[piece.length - 1]], RIM_LIFT_M) : null; };
        const pieces = trench.pieces ?? (trench.proposed ? (trench.openings ?? []).map((o) => { const at = (q) => SceneDrillLogs.chainage([flat[0], [q[0], q[1], 0]])[1]; return [at(o.line[0]), at(o.line[o.line.length - 1]), 'trench']; }) : [[0, total, 'trench']]);
        const paths = [], marks = [];
        for (const [a, b, kind] of pieces) {
            const path = stretch(a, b);
            if (!path)
                continue;
            paths.push(path);
            if (kind === 'stepped' && (trench.bench_m ?? 0) > 0)
                for (let m = a + trench.bench_m; m < b - 1e-6; m += trench.bench_m) {
                    const ends = point(m);
                    if (ends)
                        marks.push({ at: ends[0], toward: ends[1], kind: 'tick', length: BENCH_PX });
                }
        }
        for (const at of trench.pits ?? []) {
            const ends = point(at);
            if (ends)
                marks.push({ at: ends[0], toward: ends[1], kind: 'square', length: PIT_PX });
        }
        const far = half > 0 ? { far: { metres: half, px: SceneLines.reach(SceneLines.WEIGHTS.survey) } } : {};
        const sleeves = (trench.deposit_crossings ?? []).map(c => ({ paths: [stretch(c.from_m, c.to_m)].filter((p) => !!p), colour: SceneInspection.hexColour(c.colour) ?? colour, weight: 'sleeve', key, ...far })).filter(x => x.paths.length);
        return [...sleeves, { paths, colour, weight: 'survey', key, marks, ...far }];
    }
    // A whole number in a texel's red, green and blue, as cutNumber reads it.
    function put24(data, at, value) { const v = Math.max(0, Math.min(16777215, Math.round(value))); data[at] = (v >> 16) & 255; data[at + 1] = (v >> 8) & 255; data[at + 2] = v & 255; }
    // The ring around a footprint's opening: its left edge out, its right edge back, closed.
    function footprintRing(line, half) {
        const left = [], right = [];
        for (let i = 0; i < line.length; i++) {
            const a = line[Math.max(0, i - 1)], b = line[Math.min(line.length - 1, i + 1)];
            let ux = b[0] - a[0], uy = b[1] - a[1];
            const L = Math.hypot(ux, uy) || 1;
            ux /= L;
            uy /= L;
            left.push([line[i][0] - uy * half, line[i][1] + ux * half]);
            right.push([line[i][0] + uy * half, line[i][1] - ux * half]);
        }
        return [...left, ...right.reverse(), left[0]];
    }
    // The cut and the rims of the trenches ``shown`` (their indices among the textured layers), the
    // legs laid in textures of at most ``most`` texels a side, for the ground scene_three draws.
    function trenchCutOf(shown, most) {
        const legs = [], lines = [];
        for (const index of shown) {
            const trench = S.textured[index].trench, colour = trench.outline_rgb || trench.footprint?.outline_rgb || drillStyle.trench_color, dashed = trench.outline_style === 'dashed', key = `trench:${index}`;
            let widest = 0;
            for (const f of trench.openings ?? (trench.footprint ? [trench.footprint] : [])) {
                if (!(f.half_width_m > 0) || f.line.length < 2)
                    continue;
                if (trench.cut !== false)
                    for (let i = 1; i < f.line.length; i++)
                        legs.push([f.line[i - 1][0] - O[0], f.line[i - 1][1] - O[1], f.line[i][0] - O[0], f.line[i][1] - O[1], f.half_width_m]);
                widest = Math.max(widest, f.half_width_m);
                lines.push({ paths: [onGround(footprintRing(f.line, f.half_width_m), RIM_LIFT_M)], colour, weight: 'track', dashed, key });
            }
            lines.push(...trenchLines(trench, colour, key, trench.cut === false ? 0 : widest));
        }
        // The ground over a cloud drawn is cut open too, so the cloud is seen where the ground model
        // would cover it.
        for (const k of cloudsDrawn())
            legs.push(...SceneClouds.cutLegs(CLOUDS[k], O));
        legs.splice(most);
        if (!legs.length)
            return { textures: null, grid: [0, 0, 1, 0], size: [1, 1, 1, 1], rows: 1, lines };
        let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
        for (const [ax, ay, bx, by, h] of legs) {
            x0 = Math.min(x0, ax - h, bx - h);
            y0 = Math.min(y0, ay - h, by - h);
            x1 = Math.max(x1, ax + h, bx + h);
            y1 = Math.max(y1, ay + h, by + h);
        }
        // Cells of at least 4 m, at most 256 along either side of the legs' box.
        const cell = Math.max(4, Math.max(x1 - x0, y1 - y0) / 256), nx = Math.floor((x1 - x0) / cell) + 1, ny = Math.floor((y1 - y0) / cell) + 1;
        const lists = Array.from({ length: nx * ny }, () => []);
        legs.forEach(([ax, ay, bx, by, h], k) => {
            const i0 = Math.floor((Math.min(ax, bx) - h - x0) / cell), i1 = Math.floor((Math.max(ax, bx) + h - x0) / cell);
            const j0 = Math.floor((Math.min(ay, by) - h - y0) / cell), j1 = Math.floor((Math.max(ay, by) + h - y0) / cell);
            for (let j = Math.max(0, j0); j <= Math.min(ny - 1, j1); j++)
                for (let i = Math.max(0, i0); i <= Math.min(nx - 1, i1); i++)
                    if (lists[j * nx + i].length < CUT_LEGS)
                        lists[j * nx + i].push(k);
        });
        const total = lists.reduce((sum, list) => sum + list.length, 0), width = 256, height = Math.max(1, Math.ceil(total / width));
        const cells = new Uint8Array(nx * ny * 4), list = new Uint8Array(width * height * 4), segs = new Uint8Array(5 * legs.length * 4);
        let next = 0;
        lists.forEach((own, c) => { put24(cells, 4 * c, next); cells[4 * c + 3] = own.length; for (const k of own) {
            put24(list, 4 * next, k);
            next++;
        } });
        legs.forEach(([ax, ay, bx, by, h], k) => [ax - x0, ay - y0, bx - x0, by - y0, h].forEach((value, j) => put24(segs, 4 * (5 * k + j), value * 100)));
        return { textures: { cells: { width: nx, height: ny, data: cells }, list: { width, height, data: list }, segs: { width: 5, height: legs.length, data: segs } }, grid: [x0, y0, cell, 1], size: [nx, ny, width, height], rows: legs.length, lines };
    }
    // One set per source - the IP lines, the walked ground, a delivered interpretation - each with
    // its own toggle, because they answer different questions and a reader wants one of them at a
    // time.
    // scene_three loads and lays each source's rings itself; the page holds them too, for the
    // labels, the details and the camera's framing, each ring listed by its source and place.
    const overlayFeatures = [], overlayVisible = [], overlayRings = [], overlayLoads = [], overlayStatus = [];
    function overlayLoadStatus(oi) { const label = document.getElementById('overlay-status-' + oi); if (!label)
        return; label.textContent = overlayStatus[oi] === 'loading' ? say('Loading selected context…') : overlayStatus[oi] === 'error' ? say('The selected context could not be loaded or verified. Toggle it off and on to retry.') : ''; }
    function releaseOverlay(oi) { overlayLoads[oi] = null; for (let i = overlayFeatures.length - 1; i >= 0; i--)
        if (overlayFeatures[i].ov === oi)
            overlayFeatures.splice(i, 1); overlayRings[oi] = null; overlayStatus[oi] = 'idle'; overlayLoadStatus(oi); if (inspector)
        inspector.setOverlays(overlayFeatures); }
    function ensureOverlay(oi) {
        if (!overlayVisible[oi] || overlayRings[oi] || overlayLoads[oi] || overlayStatus[oi] === 'error' || contextLost)
            return;
        const ov = S.overlays[oi], token = {};
        overlayLoads[oi] = token;
        overlayStatus[oi] = 'loading';
        overlayLoadStatus(oi);
        const selected = () => overlayVisible[oi] && !contextLost && overlayLoads[oi] === token;
        function installRings(rings) {
            if (!selected())
                return;
            overlayRings[oi] = rings;
            rings.forEach((feature, ri) => overlayFeatures.push({ ov: oi, ri, feature }));
            overlayLoads[oi] = null;
            overlayStatus[oi] = 'ready';
            overlayLoadStatus(oi);
            if (inspector) {
                inspector.setOverlays(overlayFeatures);
                draw();
            }
        }
        if (Array.isArray(ov.rings))
            installRings(ov.rings);
        else
            SceneAssets.load(ov.rings).then(installRings).catch(() => { if (!selected())
                return; releaseOverlay(oi); overlayStatus[oi] = 'error'; overlayLoadStatus(oi); });
    }
    (S.overlays || []).forEach((ov, oi) => { overlayVisible[oi] = ov.visible_default !== false; ensureOverlay(oi); });
    // Ground reference: a grid at the median ground elevation, so depth below surface is readable.
    const GEXT = TER ? TER.extent : [B.emin, B.nmin, B.emax, B.nmax];
    const STEP = SceneTools.niceLength(Math.max(GEXT[2] - GEXT[0], GEXT[3] - GEXT[1]) / 6);
    const gridE = [], gridN = [];
    for (let x = Math.ceil(GEXT[0] / STEP) * STEP; x <= GEXT[2]; x += STEP)
        gridE.push(x);
    for (let y = Math.ceil(GEXT[1] / STEP) * STEP; y <= GEXT[3]; y += STEP)
        gridN.push(y);
    // The grid follows the ground, one segment per terrain cell, so it reads as a surface.
    function gridOn(drop) {
        const arr = [];
        function seg(x0, y0, x1, y1) {
            const d = Math.hypot(x1 - x0, y1 - y0);
            const n = Math.max(1, TSTEP > 0 ? Math.min(400, Math.ceil(d / TSTEP)) : 1);
            let px = x0, py = y0, pz = GZ(x0, y0) - drop;
            for (let k = 1; k <= n; k++) {
                const t = k / n, x = x0 + (x1 - x0) * t, y = y0 + (y1 - y0) * t, z = GZ(x, y) - drop;
                arr.push(px, py, pz, x, y, z);
                px = x;
                py = y;
                pz = z;
            }
        }
        gridE.forEach(x => seg(x, GEXT[1], x, GEXT[3]));
        gridN.forEach(y => seg(GEXT[0], y, GEXT[2], y));
        seg(GEXT[0], GEXT[1], GEXT[2], GEXT[1]);
        seg(GEXT[2], GEXT[1], GEXT[2], GEXT[3]);
        seg(GEXT[2], GEXT[3], GEXT[0], GEXT[3]);
        seg(GEXT[0], GEXT[3], GEXT[0], GEXT[1]);
        return arr;
    }
    // The grid lines are lifted a little off the ground, which is drawn opaque where nothing lies
    // beneath it: the ground's triangles and the lines' interpolated heights part by a fraction of
    // a terrain cell's relief, and lines laid exactly on it would break up behind it.
    const groundGrid = gridOn(-Math.max(1, LIFT * 0.25));
    const RL_TOP = TER ? Math.max(TER.max, B.zmax) : B.zmax, RL_STEP = SceneTools.niceLength(Math.max(1, RL_TOP - B.zmin) / 6), rlTicks = [];
    // The floor is level at one elevation under everything drawn: the bottom of a true-scale box
    // whose top is the ground grid, to read positions and depths against wherever the camera
    // stands. The RL post runs from it to the top of the ground.
    const FLOOR_RL = Math.floor(B.zmin / RL_STEP) * RL_STEP;
    for (let z = FLOOR_RL; z <= RL_TOP; z += RL_STEP)
        rlTicks.push(z);
    const rlPost = (() => { if (localHole || rlTicks.length < 2)
        return null; const x = GEXT[0], y = GEXT[1], d = STEP * 0.12, arr = [x, y, rlTicks[0], x, y, rlTicks[rlTicks.length - 1]]; rlTicks.forEach(z => arr.push(x, y, z, x + d, y, z)); return arr; })();
    // A magnetic body's cells stop about this far below the ground, its model's core depth.
    const FLOOR_M = (S.core_depth_m != null && isFinite(S.core_depth_m)) ? S.core_depth_m : 0;
    // The floor is a reference, not where bodies stop, so the view says where they do.
    function floorNote() {
        return FLOOR_M > 0 ? format("A level floor at RL {0} under everything drawn. Each body is drawn down to its own model's core depth ({1} m below ground for this view's magnetic models); a part whose base is flat there was cut by that limit, not by geology.", FLOOR_RL.toFixed(0), FLOOR_M.toFixed(0))
            : format("A level floor at RL {0} under everything drawn. Each body is drawn down to its own model's core depth; a part whose base is flat there was cut by that limit, not by geology.", FLOOR_RL.toFixed(0));
    }
    // The floor is the box's bottom edge at its RL and its upright edges up to the ground grid's
    // corners, the corner the RL post stands on left to the post. A full grid of lines at the floor
    // repeated the ground grid's a kilometre lower, and in perspective the two sets never lie over
    // one another: the floor showed as a second, offset grid (the owner's report of 19 November
    // 2026). The ground grid's labels name the lines; the floor names its RL.
    function floorFrame(z) {
        const arr = [];
        const corners = [[GEXT[0], GEXT[1]], [GEXT[2], GEXT[1]], [GEXT[2], GEXT[3]], [GEXT[0], GEXT[3]]];
        corners.forEach(([x, y], i) => { const [nx, ny] = corners[(i + 1) % 4]; arr.push(x, y, z, nx, ny, z); if (!(rlPost && i === 0))
            arr.push(x, y, z, x, y, GZ(x, y)); });
        return arr;
    }
    const floorGrid = localHole ? null : floorFrame(FLOOR_RL);
    let showFloor = true;
    // A dropper is a vertical line from a body's shallowest point up to the ground, labelled with
    // its depth to top: a body that records its top (a shell, its pieces' shallowest, a deposit body
    // or a coincidence volume, each counted on its cells) drops from the middle of the top face of its
    // cell that lies least far below the ground (SceneCellBodies.top), worked out once its cells are
    // read; none where no cell lies below the ground. A body whose record puts its top at the ground
    // (0 m, as many of a licence's bodies cut at the terrain are) has none: its dropper would be a
    // point, and its label would stand on the body's name.
    const bodyTops = new WeakMap();
    function bodyTop(i) {
        const depth = S.bodies[i].depth_to_top_m, cells = meshes[i]?.cells;
        if (depth == null || !isFinite(depth) || depth <= 0 || !cells)
            return null;
        if (!bodyTops.has(cells))
            bodyTops.set(cells, SceneCellBodies.top(cells, GZ));
        return bodyTops.get(cells);
    }
    // Whether a body's dropper is drawn: every body's while Depth-to-top droppers is on, and a
    // deposit body's while the pointer is over it.
    function dropped(i) { return showDepths || (hoveredBody === `body:${i}` && !!S.bodies[i].deposit); }
    // The droppers drawn: each body shown, ghosts aside, whose dropper is drawn and that records its
    // top, as pairs of points.
    function droppers() {
        const points = [];
        S.bodies.forEach((_, i) => { const top = dropped(i) && visible[i] && !ghostBody(i) ? bodyTop(i) : null; if (top)
            points.push(...top, top[0], top[1], GZ(top[0], top[1])); });
        return points;
    }
    const holes = (S.drillholes || []).map((h, i) => ({ h, z: h.z, d: h.depth_m, e1: h.e1, n1: h.n1, z1: h.z1, kind: h.kind || 'historical', path: drillLogData.paths[String(i)] || null, path_basis: drillLogData.path_basis[String(i)] || null }));
    // The page builds no geometry for the drill logs: each builder says what scene_three draws, the
    // ``paths`` a line follows, the ``shape`` of a core pXRF track or the ``point`` a point log's
    // marker stands on. A line is trace_minimum_px across, a logged interval's sleeve two pixels
    // more, so it still shows around the trace.
    function holeMesh(list, colour, radius = drillStyle.radius_m, minimumPx = drillStyle.trace_minimum_px + (radius > drillStyle.radius_m ? 2 : 0)) {
        const paths = list.filter(o => o.path && o.path.length > 1).map(o => o.path);
        return paths.length ? { colour, radius, minimum_px: minimumPx, paths } : null;
    }
    function ribbonMesh(geometry, colour, hatch) { return geometry.indices.length ? { colour, hatch, shape: geometry } : null; }
    function pointMesh(point, colour) { return { colour, point }; }
    // The drill holes switch (showHoles) shows every hole; each area's recorded holes have a switch
    // of their own (holeAreaOn), and so do its proposed holes (proposedAreaOn). The logs drawn are
    // rebuilt from the holes shown.
    const holeAreaOn = {}, proposedAreaOn = {};
    holes.forEach(o => { (o.kind === 'proposed' ? proposedAreaOn : holeAreaOn)[layerArea(o.h)] = true; });
    function holeAreaShown(i) { const o = holes[i]; return (o?.kind === 'proposed' ? proposedAreaOn : holeAreaOn)[layerArea(o?.h)] !== false; }
    // A swatch of a proposed hole's colour, its drill package's (SceneInspection.proposedColour).
    const proposedSwatch = (p) => `<span class="sw" style="background:rgb(${SceneInspection.proposedColour(p, drillStyle.planned_color).map(v => Math.round(v * 255)).join(',')})"></span>`;
    // Whether any recorded hole is drawn: whether one has a trace.
    const tracedHoles = holes.some(o => o.kind !== 'proposed' && (o.path?.length ?? 0) > 1);
    let showHoles = true;
    const drillLogs = SceneDrillLogs.create(drillLogData, S, holeMesh, pointMesh, drillStyle, holeAreaShown, ribbonMesh);
    // Each stretch of a hole inside a deposit-hypothesis body (scene_deposits.hole_crossings): a
    // sleeve as wide as a proposed hole's target interval, in the body's fill as it is drawn, drawn
    // while the body and the hole are shown. A stretch whose body the page lacks is not drawn.
    const crossings = holes.flatMap((o, i) => (o.h.deposit_crossings || []).map(c => {
        const body = nodeIndex.get(c.node_id), piece = o.path ? SceneDrillLogs.along(o.path, c.from_m, c.to_m) : null;
        return { c, hole: i, body: body ?? -1, placed: !!piece && body !== undefined, mesh: piece && body !== undefined ? holeMesh([{ path: piece }], colourByModel && modelColour(body) || (SceneInspection.hexColour(c.colour) ?? drillStyle.planned_color), drillStyle.proposed_target_radius_m, drillStyle.trace_minimum_px + 4) : null };
    })).filter(x => x.placed);
    const crossingShown = (x) => showHoles && visible[x.body] && holeAreaShown(x.hole);
    // Where the camera was when the drill symbols were last drawn, which the track labels follow.
    let drillView = null;
    function rebuildHoles() { drillLogs.refresh(); if (inspector)
        inspector.setIntervals(drillLogs.picks); }
    let currentMvp = null, viewW = 1, viewH = 1;
    function mulVec(m, v) { const o = [0, 0, 0, 0]; for (let i = 0; i < 4; i++) {
        let s = 0;
        for (let j = 0; j < 4; j++)
            s += m[j * 4 + i] * v[j];
        o[i] = s;
    } return o; }
    function project(e, n, z) {
        if (!currentMvp)
            return null;
        const c = mulVec(currentMvp, [e - O[0], n - O[1], (z - O[2]) * vexag, 1]);
        if (c[3] <= 0)
            return null;
        return { x: (c[0] / c[3] * 0.5 + 0.5) * viewW, y: (1 - (c[1] / c[3] * 0.5 + 0.5)) * viewH };
    }
    function fmt(v, d) { return v == null || !isFinite(v) ? '-' : v.toFixed(d === undefined ? 0 : d); }
    // The corners of the box everything is drawn in, the ground grid's and the floor's included,
    // scene-relative in displayed metres.
    function sceneCorners() {
        const x0 = Math.min(B.emin, GEXT[0]) - O[0], x1 = Math.max(B.emax, GEXT[2]) - O[0], y0 = Math.min(B.nmin, GEXT[1]) - O[1], y1 = Math.max(B.nmax, GEXT[3]) - O[1];
        const z0 = (Math.min(B.zmin, FLOOR_RL) - O[2]) * vexag, z1 = (Math.max(B.zmax, RL_TOP) - O[2]) * vexag, out = [];
        for (const x of [x0, x1])
            for (const y of [y0, y1])
                for (const z of [z0, z1])
                    out.push([x, y, z]);
        return out;
    }
    function mat4() { return new Float32Array(16); }
    // A perspective whose middle is drawn ``shift`` (normalised device coordinates) off the screen's.
    function persp(fov, asp, near, far, shift = [0, 0]) { const f = 1 / Math.tan(fov / 2), m = mat4(); m[0] = f / asp; m[5] = f; m[8] = -shift[0]; m[9] = -shift[1]; m[10] = (far + near) / (near - far); m[11] = -1; m[14] = 2 * far * near / (near - far); return m; }
    function mul(a, b) { const o = mat4(); for (let i = 0; i < 4; i++)
        for (let j = 0; j < 4; j++) {
            let s = 0;
            for (let k = 0; k < 4; k++)
                s += a[k * 4 + j] * b[i * 4 + k];
            o[i * 4 + j] = s;
        } return o; }
    // The camera of the frame about to be drawn, which picking and the labels then follow.
    function viewFrame() {
        const cssW = canvas.clientWidth, cssH = canvas.clientHeight;
        // The eye is the view's translation turned back by its rotation (the view is a rigid motion).
        const view = camera.view(), t = [view[12], view[13], view[14]], eye = [0, 1, 2].map(j => -(view[j * 4] * t[0] + view[j * 4 + 1] * t[1] + view[j * 4 + 2] * t[2]));
        // Near and far span the drawn scene as seen from the eye (``SceneCamera.depthRange``).
        const { near, far } = SceneCamera.depthRange(eye, sceneCorners(), camera.distance);
        const proj = persp(camera.fov, cssW / cssH, near, far, camera.shift), mvp = mul(proj, view);
        currentMvp = mvp;
        viewW = cssW;
        viewH = cssH;
        followLegendView();
        drillView = { eye, right: [view[0], view[4], view[8]], pxm: 2 * Math.tan(camera.fov / 2) / Math.max(1, cssH), vexag };
        return { view, eye, near, far, proj, mvp, drill: drillView };
    }
    // The view drawn by three.js (SceneThree), made the first time it is drawn, when every layer the
    // page reads is in place. It draws what the page shows: the ground at its opacity with the
    // geology filled on it, the shells, deposit bodies and geological surfaces at theirs
    // (isolation's ghosts among them), the sections, sample markers and trenches with the ground cut
    // open over them, the drill holes with their logs, core pXRF tracks and stretches inside the
    // deposit bodies, the outlines, the licence boundary, the frame's lines, the slice and the
    // measured line.
    let three = null;
    function threeEngine() {
        return three ??= SceneThree.create({ canvas, context, scene: S, holes, drillStyle, vertices: surfaceVertices, faces: meshFaces, decoderReady,
            ground: GRID && { nx: GRID.nx, ny: GRID.ny, supported: GRID.supported, nodes: () => groundNodes(GRID) },
            lines: { grid: { points: [...groundGrid, ...rlPost ?? []], ...FRAME_LINES.grid }, floor: floorGrid && { points: floorGrid, ...FRAME_LINES.floor },
                droppers: FRAME_LINES.droppers }, relief: { shadow: GROUND_SHADOW, sun: GROUND_SUN }, style: sceneStyle, groundZ: GZ, drape: onGround, glow: glowOf,
            halo: { px: HALO_PX, alpha: HALO_ALPHA, glsl: HALO_FADE_GLSL },
            rank: { body: i => GROUND_RANK - BODY_RANK[i], beyond: i => 2 * GROUND_RANK - BODY_RANK[i] },
            installed: (i, bounds, cells) => { Object.assign(meshes[i], { bounds, geometry: 'ready', cells }); }, changed: now => now ? draw() : requestDraw(), rested: () => hover.again(),
            textured: { uvs: record => b64f(record.uv), markerOffsets, markerGlsl: MARKER_GLSL, markerPx: MARKER_PX, stretched: () => sectionStretch },
            trenches: { glsl: TRENCH_CUT_GLSL, cut: trenchCutOf, key: () => cloudsDrawn().join(',') },
            logs: () => ({ meshes: [...drillLogs.meshes, ...drillLogs.trackMeshes], picks: drillLogs.picks }), crossings: crossings.map(x => x.mesh) });
    }
    // The key of the feature whose details are open, which three.js outlines.
    function openFeature() { const open = document.getElementById('feature-inspector'); return open && !open.hidden ? open.dataset.feature ?? null : null; }
    // The IP line whose details are open, by its id: a ring of an outline layer with stations.
    function openLine() { const match = /^overlay:(\d+):(\d+)$/.exec(openFeature() ?? ''); const ring = match ? overlayRings[+match[1]]?.[+match[2]] : null; return ring?.stations && ring.label ? ring.label : null; }
    // The feature highlighted under the pointer (SceneHover): an outline on the ground is drawn
    // heavier, an IP line with its curtains' frames (SceneThree's highlight); a body is outlined
    // lightly (SceneThree's hover) and named though it is too weak to glow (drawLabels).
    let hovered = null, hoveredBody = null;
    function highlightUnder(key) {
        const line = key?.startsWith('overlay:') ? key : null, body = key?.startsWith('body:') ? key : null;
        if (line === hovered && body === hoveredBody)
            return;
        hovered = line;
        hoveredBody = body;
        three?.highlight(line);
        requestDraw();
    }
    // The view is drawn once a frame however many changes come within it (requestDraw): the camera
    // turned or zoomed, a slider moved, a layer arrived, the feature under the pointer changed. Each
    // change is made to the page's state as it comes, so the frame drawn holds every one; draw()
    // draws at once, in place of the frame waiting, and whatever reads what is drawn (a press, a
    // click or a key, the point a gesture turns about, the hover's read) first draws the frame
    // waiting (drawWaiting), so it reads the view as the reader has left it.
    const frameDraw = SceneTools.nextFrame(() => draw());
    function requestDraw() { frameDraw.request(); }
    function drawWaiting() { if (frameDraw.pending())
        draw(); }
    for (const type of ['pointerdown', 'pointerup', 'click', 'dblclick', 'contextmenu', 'keydown'])
        window.addEventListener(type, drawWaiting, { capture: true });
    function draw() {
        frameDraw.cancel();
        syncIsolation();
        if (contextLost || applyingRestoredState || switchingArea)
            return;
        sceneRevision++;
        if (inspector)
            inspector.changed();
        const engine = threeEngine(), { view, proj, near, far, drill } = viewFrame();
        S.bodies.forEach((_, i) => {
            const ghost = ghostBody(i);
            engine.show(`body:${i}`, !!visible[i]);
            engine.opacity(`body:${i}`, ghost ? GHOST_ALPHA : bodyOpacity(i), ghost);
            if (isDeposit(i))
                engine.colour(`body:${i}`, meshes[i].colour);
        });
        geoMeshes.forEach((_, i) => { engine.show(`geology:${i}`, !!geoVisible[i]); engine.opacity(`geology:${i}`, ghostGeology(i) ? GHOST_ALPHA : 1); });
        holes.forEach((_, i) => engine.show(`hole:${i}`, showHoles && holeAreaShown(i)));
        engine.show('logs', showHoles);
        crossings.forEach((x, k) => engine.show(`crossing:${k}`, crossingShown(x)));
        // While an IP line's details are open its curtains alone are drawn of the IP sections shown.
        const line = openLine();
        textured.forEach(m => engine.show(`textured:${m.index}`, !!texturedVisible[m.toggle] && (!line || S.textured[m.index].line_id === undefined || S.textured[m.index].line_id === line)));
        (S.overlays || []).forEach((_, oi) => engine.show(`overlay:${oi}`, !!overlayVisible[oi]));
        engine.show('boundary', showBoundary);
        engine.show('ground', groundOpacity > 0 && GROUND_CELLS > 0);
        engine.opacity('ground', groundOpacity);
        PICTURES.forEach((record, k) => { engine.show(`picture:${k}`, isPhoto(record) ? pictureChosen === k : !!gridShown[k]); if (!isPhoto(record))
            engine.opacity(`picture:${k}`, gridOpacity[k]); });
        engine.show('grid', showGround);
        engine.show('floor', showFloor);
        engine.show('blocks', bodiesAsBlocks);
        engine.droppers(droppers());
        engine.clip(clip);
        engine.measure(measurePoints.length === 2 ? measurePoints : null);
        syncModels();
        syncClouds();
        engine.sketch(sketch.drawings());
        engine.outline(openFeature());
        engine.hover(hoveredBody);
        engine.setCamera({ view, projection: proj, near, far, eye: drill.eye, right: drill.right, pxm: drill.pxm, vexag, distance: camera.distance, width: canvas.clientWidth, height: canvas.clientHeight });
        engine.redraw();
        // The tree's loading marks and the status line under it follow the engine's loads.
        meshes.forEach((m, i) => { m.geometry = engine.state(`body:${i}`); });
        textured.forEach(m => { m.geometry = engine.state(`textured:${m.index}`); });
        pictureStates = PICTURES.map((_, k) => engine.state(`picture:${k}`));
        layerLoadStatus();
        document.getElementById('transparency-status').textContent = engine.transparency ? '' : say('Opaque surfaces: this device does not support blended transparency.');
        updateStatus();
        updateCompass();
        if (minimap && !minimapHost.hidden)
            minimap.draw(minimapLines(), minimapCamera(view, canvas.clientWidth / canvas.clientHeight));
        drawLabels();
        linkChanged?.();
    }
    // Whether the layer a key names is drawn as a ghost while another is isolated: a ghost is never
    // picked, by a click or under the cursor.
    function ghostKey(key) { return key.startsWith('body:') ? ghostBody(+key.slice(5)) : key.startsWith('geology:') && ghostGeology(+key.slice(8)); }
    // What three.js finds drawn under a point on the screen, among the layers ``accept`` takes; for
    // the cursor, the measure and the camera, everything but the outlines on the ground and ghosts.
    const onSurface = (key) => !key.startsWith('overlay:') && !ghostKey(key);
    // A section cut through a model spans the model's box but is drawn only in the cells it holds;
    // elsewhere a pick looks past it. ``under`` holds what is drawn under the point, gathered for an
    // ``accept`` that takes at least what this one does.
    function firstUnder(under, accept = onSurface) {
        const hit = under?.first(accept) ?? null;
        return hit?.key === 'section' && !sections?.covers(hit.point) ? under.first(key => key !== 'section' && accept(key)) : hit;
    }
    function threePick(x, y, accept = onSurface) { return firstUnder(three?.under(x, y, accept) ?? null, accept); }
    // The point drawn under the pointer, in true metres from the scene's origin.
    function pointAt(x, y) { return threePick(x, y)?.point ?? null; }
    // Each label's size on the screen by its class and text, measured once in the page's own styles.
    const labelSizes = new Map();
    function measureLabels(host, items) {
        const missing = new Map();
        for (const item of items) {
            const id = `${item.cls}\n${item.text}`;
            if (!labelSizes.has(id))
                missing.set(id, item);
        }
        if (!missing.size)
            return;
        const probes = [...missing].map(([id, item]) => { const probe = document.createElement('div'); probe.className = item.cls; probe.textContent = item.text; probe.style.visibility = 'hidden'; host.append(probe); return [id, probe]; });
        for (const [id, probe] of probes) {
            const box = probe.getBoundingClientRect();
            labelSizes.set(id, [box.width, box.height]);
            probe.remove();
        }
    }
    // The panels over the view, which a label under them would be hidden by: the action bar and the
    // panel open beside it among them, and the guide while it shows.
    const LABEL_OBSTACLES = ['toolbar', 'action-bar', 'dock', 'compass', 'coords', 'slice-panel', 'volume-panel', 'measure-panel', 'sketch-panel', 'guide'];
    function labelObstacles() {
        const out = [], host = canvas.getBoundingClientRect();
        for (const id of LABEL_OBSTACLES) {
            const element = document.getElementById(id);
            if (!element || element.hidden || element.style.display === 'none')
                continue;
            const box = element.getBoundingClientRect();
            if (box.width > 0 && box.height > 0)
                out.push({ x0: box.left - host.left, y0: box.top - host.top, x1: box.right - host.left, y1: box.bottom - host.top });
        }
        return out;
    }
    // What an outline's label names on the screen: an area at the middle of its outline, a line at
    // its midpoint, and how far across the screen either is drawn, which its label must fit within.
    function outlineReach(points) {
        let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
        for (const p of points) {
            const q = project(p[0], p[1], GZ(p[0], p[1]));
            if (!q)
                continue;
            x0 = Math.min(x0, q.x);
            y0 = Math.min(y0, q.y);
            x1 = Math.max(x1, q.x);
            y1 = Math.max(y1, q.y);
        }
        return x1 >= x0 ? Math.hypot(x1 - x0, y1 - y0) : 0;
    }
    // The label of a body whose run ranks barren ground first takes its place after the others':
    // its order is offset by more than any area ranks bodies.
    const BARREN_LABEL_ORDER = 100000;
    // A body is too weak to glow by the band its page records; a page that records none (written
    // before 30 November 2026) names every body. With Label every anomaly body off, one too weak to
    // glow is named, and its dropper labelled, only while the pointer is over it or its details are
    // open (``unnamed``).
    function tooWeak(i) { const d = S.bodies[i].deposit, band = d?.glow ?? d?.evidence; return band != null && !GLOW[band]; }
    function unnamed(i) { return !labelEverything && tooWeak(i) && hoveredBody !== `body:${i}` && openFeature() !== `body:${i}`; }
    function drawLabels() {
        const host = document.getElementById('labels');
        const candidates = [];
        const at = (e, n, z) => SceneTools.kept(clip, e - O[0], n - O[1], z - O[2]) ? project(e, n, z) : null;
        const eye = (e, n, z) => { if (!currentMvp)
            return 0; const c = mulVec(currentMvp, [e - O[0], n - O[1], (z - O[2]) * vexag, 1]); return c[3]; };
        // A label of a kind (SceneLabels.RANKS) and class at a point, with its place among its kind.
        function put(kind, cls, text, point, pos, extra = {}) {
            if (!pos || pos.x < -80 || pos.y < -40 || pos.x > viewW + 80 || pos.y > viewH + 40)
                return;
            candidates.push({ text: SceneInspection.value(text), kind, cls, x: pos.x, y: pos.y, width: 0, height: 0, rank: SceneLabels.RANKS[kind] ?? SceneLabels.RANKS.feature, order: 0, depth: point ? eye(...point) : 0, ...extra });
        }
        // The ticks along each edge of the ground grid and up the RL post, every one a candidate; each
        // axis then keeps the round values whose labels clear each other at this distance.
        const ticks = [];
        function axis(items, index, first = 0) {
            const own = [];
            items.forEach((item, k) => { const before = candidates.length; put('tick', item.cls || 'tick', item.text, item.point, project(...item.point), { order: first + k }); if (candidates.length > before) {
                const tick = candidates.pop();
                tick.index = index(item.value, k);
                own.push(tick);
            } });
            ticks.push([own, tick => tick.index]);
        }
        // The RL post stands at the grid's south-west corner, so the grid lines through that corner,
        // or within a quarter of a grid step of it, are left unlabelled there: their labels sat on the
        // post's RL ticks.
        const atPost = (x, y) => !!rlPost && Math.abs(x - GEXT[0]) < STEP / 4 && Math.abs(y - GEXT[1]) < STEP / 4;
        if (showGround) {
            axis(gridE.filter(x => !atPost(x, GEXT[1])).map(x => ({ value: x, text: (localHole ? 'X' : letter('E')) + ' ' + x.toFixed(0), point: [x, GEXT[1], GZ(x, GEXT[1])] })), value => Math.round(value / STEP));
            axis(gridN.filter(y => !atPost(GEXT[0], y)).map(y => ({ value: y, text: (localHole ? 'Y' : letter('N')) + ' ' + y.toFixed(0), point: [GEXT[0], y, GZ(GEXT[0], y)] })), value => Math.round(value / STEP));
            // The post's foot is the floor's corner, so its lowest tick names the floor; the post keeps
            // the ticks counted from the floor up.
            if (rlPost)
                axis(rlTicks.map((z, k) => ({ value: z, text: k === 0 && floorGrid && showFloor ? `${say('Floor')} ${say('RL')} ${z.toFixed(0)}` : `${say('RL')} ${z.toFixed(0)}`, cls: k === 0 && floorGrid && showFloor ? 'tick floor' : 'tick', point: [GEXT[0], GEXT[1], z] })), (_value, k) => k, -rlTicks.length);
            if (localHole) {
                const mx = (GEXT[0] + GEXT[2]) / 2;
                put('area', 'ground', say('Relative origin plane — not observed ground'), null, project(mx, GEXT[3], GZ(mx, GEXT[3])));
            }
        }
        // Without the post the floor is named at its corner under the grid's south-west corner.
        if (floorGrid && showFloor && !(showGround && rlPost))
            put('tick', 'tick floor', `${say('Floor')} ${say('RL')} ${FLOOR_RL.toFixed(0)}`, null, project(GEXT[0], GEXT[1], FLOOR_RL));
        // A body's dropper is labelled as its name is (unnamed); a deposit body's depth is written on
        // its name instead (below), since its name stands at its top, where the depth's own label found
        // no room on a licence-wide view.
        if (showDepths)
            S.bodies.forEach((bd, i) => {
                const top = visible[i] && !ghostBody(i) && !unnamed(i) && !bd.deposit ? bodyTop(i) : null;
                if (!top)
                    return;
                put('depth', 'depth', `${fmt(bd.depth_to_top_m)} m`, null, at(top[0], top[1], (top[2] + GZ(top[0], top[1])) / 2), { key: `body:${i}`, order: i, beside: true });
            });
        // A body a deposit-hypotheses run ranked is named, while shown, above its top by its rank, its
        // leading deposit model's short name and that model's support ratio and band of evidence
        // (SceneInspection.depositLabel), in one style whatever its run ranks first (the owner's
        // decisions of 3 and 4 December 2026). The name of a
        // body its run ranks barren ground first takes its place after the others' (the owner's choice
        // of 2 December 2026), so in a crowd the names of the bodies their runs rank a deposit model
        // first keep their places; its full name is the label's hover and heads its details. Every
        // body is named whenever it is shown, whatever its support ratio (the owner's decision of 14
        // December 2026); with Label every anomaly body off, one too weak to glow only while the pointer
        // is over it or its details are open (the owner's request of 9 December 2026), each name in the
        // one style and size: a name whose places beside its body are taken moves to the nearest
        // clear row within SceneLabels.REACH, led back to its body by a line, and only where none is
        // clear is written over the labels there, though never under a panel (SceneLabels.place,
        // ``always``). Its dot is its leading deposit model's colour, whatever the body is filled in.
        // Bodies of equal evidence share a rank, so where two labels would read the same each carries
        // its body's name too (namedDeposits). While its dropper is drawn (dropped), a body with one
        // carries its recorded depth to top after its name.
        meshes.forEach((m, i) => {
            const deposit = S.bodies[i].deposit;
            if (!deposit || !visible[i] || ghostBody(i) || !m.bounds || unnamed(i))
                return;
            const b = m.bounds, top = [(b[0] + b[3]) / 2, (b[1] + b[4]) / 2, b[5] + 10];
            const depth = dropped(i) && bodyTop(i) ? ` · ${format('top {0} m below ground', fmt(S.bodies[i].depth_to_top_m))}` : '';
            const terms = SceneInspection.depositLabelTerms(deposit), meanings = SceneGlossary.linkedTitle(terms.map(([, term]) => term));
            put('deposit', 'deposit', SceneInspection.depositLabel(deposit, namedDeposits.has(i)) + depth, top, at(...top), { key: `body:${i}`, title: SceneInspection.shellName(S.bodies[i]) + (meanings ? `\n\n${meanings}` : ''), terms, order: (SceneInspection.barrenFirst(deposit) ? BARREN_LABEL_ORDER : 0) + deposit.rank, beside: true, always: true, swatch: `rgb(${(modelColour(i) ?? m.colour).map(v => Math.round(v * 255)).join(',')})` });
        });
        // A best-ranked proposed hole is named before the other designs collared beside it, which
        // stand beside it or give way, and the designs by their rank.
        if (showHoles)
            holes.forEach((o, i) => {
                if (!(o.path && holeAreaShown(i) && (o.kind !== 'historical' || labelHistorical)))
                    return;
                const best = !!o.h.proposal?.best, point = [o.h.e, o.h.n, o.z + 6];
                put(o.kind === 'proposed' ? (best ? 'best' : 'proposed') : 'hole', o.kind === 'proposed' ? (best ? 'hole proposed best' : 'hole proposed') : 'hole', o.h.label || o.h.id, point, at(...point), { key: `hole:${i}`, order: o.h.proposal?.rank ?? i, beside: o.kind === 'proposed' });
            });
        if (showHoles && drillView)
            drillLogs.trackLabels(drillView, O).forEach((label, k) => put('track', 'track', label.text, label.at, at(...label.at), { dy: -0.9, order: k }));
        measurePoints.forEach((q, i) => put('measure', 'measure', i ? 'B' : 'A', null, project(q[0] + O[0], q[1] + O[1], q[2] + O[2])));
        if (measurePoints.length === 2) {
            const a = measurePoints[0], b = measurePoints[1], r = SceneTools.measure(a, b);
            put('measure', 'measure', `${fmt(r.slope, 1)} m`, null, project((a[0] + b[0]) / 2 + O[0], (a[1] + b[1]) / 2 + O[1], (a[2] + b[2]) / 2 + O[2]));
        }
        sketch.labels().forEach(label => put('measure', 'hole proposed', label.text, label.at, at(...label.at), { beside: true, always: true }));
        // A dug trench shown is named at its start, where its chainage begins.
        textured.forEach(m => { const trench = S.textured[m.index].trench; if (!trench || !texturedVisible[m.toggle])
            return; const point = [trench.start[0], trench.start[1], trench.start[2] + LIFT]; put('line', 'line', trench.id, point, at(...point), { key: `trench:${m.index}`, beside: true }); });
        // An outline that carries a label is named on the ground: an area in the middle of its outline,
        // a line or any other feature at its midpoint, the line or feature only once it is drawn wide
        // enough on the screen to carry its name (SceneLabels.bySize), so far off the outlines go
        // unnamed and their names come in as the camera nears them. A trench, historical or proposed,
        // is named as a dug trench is: at its first point, where its chainage begins, however small it
        // is drawn, by its id as recorded.
        (S.overlays || []).forEach((ov, oi) => {
            if (!overlayVisible[oi])
                return;
            (overlayRings[oi] || []).forEach((r, ri) => {
                if (!r.label || !r.pts.length)
                    return;
                const role = labelRole(ov, r);
                if (role === 'trench') {
                    const [x, y] = r.pts[0], point = [x, y, GZ(x, y) + LIFT];
                    put('line', 'line', r.label, point, at(...point), { key: `overlay:${oi}:${ri}`, beside: true });
                    return;
                }
                // An IP line is named at both ends, and its stations numbered by their chainage every 100,
                // 200 or 500 metres or more, the least step that keeps the numbers apart on the screen
                // (SceneLines.stationNumbers), once the line is drawn wide enough to carry them.
                if (role === 'line' && r.stations && r.stations.length === r.pts.length && r.pts.length > 1) {
                    const key = `overlay:${oi}:${ri}`, ground = (p) => [p[0], p[1], GZ(p[0], p[1]) + LIFT];
                    for (const end of [r.pts[0], r.pts[r.pts.length - 1]]) {
                        const point = ground(end);
                        put('line', 'line', r.label, point, at(...point), { key, order: oi, beside: true });
                    }
                    const first = at(...ground(r.pts[0])), last = at(...ground(r.pts[r.pts.length - 1])), chain = Math.abs(r.stations[r.stations.length - 1] - r.stations[0]);
                    if (first && last && chain > 0) {
                        const reach = outlineReach(r.pts), { indices } = SceneLines.stationNumbers(r.stations, Math.hypot(last.x - first.x, last.y - first.y) / chain);
                        for (const i of indices) {
                            const point = ground(r.pts[i]);
                            put('station', 'station', Math.round(r.stations[i]), point, at(...point), { key, opacity: reach });
                        }
                    }
                    return;
                }
                let x = 0, y = 0;
                if (role === 'area') {
                    const xs = r.pts.map(p => p[0]), ys = r.pts.map(p => p[1]);
                    x = (Math.min(...xs) + Math.max(...xs)) / 2;
                    y = (Math.min(...ys) + Math.max(...ys)) / 2;
                }
                else {
                    [x, y] = r.pts[Math.floor(r.pts.length / 2)];
                }
                const point = [x, y, GZ(x, y) + LIFT];
                put(role, role, say(r.label), point, at(...point), { key: `overlay:${oi}:${ri}`, order: oi, ...(role === 'area' ? { beside: true } : { opacity: outlineReach(r.pts) }) });
            });
        });
        const axisTicks = ticks.flatMap(([own]) => own);
        measureLabels(host, [...candidates, ...axisTicks]);
        for (const item of [...candidates, ...axisTicks]) {
            const size = labelSizes.get(`${item.cls}\n${item.text}`);
            item.width = size[0];
            item.height = size[1];
            // The reach measured above becomes the label's opacity, from how wide it is.
            if (item.opacity !== undefined)
                item.opacity = SceneLabels.bySize(item.opacity, item.width);
            // Nearer labels of one kind take their places first.
            if (!['deposit', 'tick', 'proposed', 'best'].includes(item.kind))
                item.order = item.depth;
        }
        const kept = [];
        for (const [own, index] of ticks) {
            const step = SceneLabels.thin(own, index);
            kept.push(...own.filter(tick => index(tick) % step === 0));
        }
        const placed = SceneLabels.place([...candidates.filter(item => item.opacity === undefined || item.opacity > 0), ...kept], viewW, viewH, labelObstacles());
        const safe = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
        // A body's name moved away from its body to find a clear place is led back to it by a line
        // ending in a dot at the body, under every label (SceneLabels.leader).
        const leaders = placed.map(item => SceneLabels.leader(item)).filter((line) => !!line);
        const leaderSvg = leaders.length ? `<svg class="leaders" width="${viewW}" height="${viewH}">${leaders.map(([x0, y0, x1, y1]) => {
            const d = `M${x0.toFixed(1)} ${y0.toFixed(1)}L${x1.toFixed(1)} ${y1.toFixed(1)}`;
            return `<path class="under" d="${d}"/><path d="${d}"/><circle cx="${x0.toFixed(1)}" cy="${y0.toFixed(1)}" r="2"/>`;
        }).join('')}</svg>` : '';
        // A label drawn in the last frame that says and opens the same keeps its element, which only
        // moves to its new place, so a turn of the camera writes no label afresh; a new one is made from
        // its markup, and the labels stand in the order placed, a later one over an earlier.
        const drawn = [], held = new Map();
        if (leaderSvg) {
            labelMarkup.innerHTML = leaderSvg;
            drawn.push(labelMarkup.content.firstElementChild);
        }
        for (const item of placed) {
            const [x, y] = SceneLabels.at(item), style = [`left:${x.toFixed(1)}px`, `top:${y.toFixed(1)}px`];
            if (item.opacity !== undefined && item.opacity < 1)
                style.push(`opacity:${item.opacity.toFixed(2)}`);
            if (item.swatch)
                style.push(`--swatch:${item.swatch}`);
            const open = `<div class="${item.cls}"${item.key ? ` data-inspect="${safe(item.key)}"` : ''}${item.title ? ` title="${safe(item.title)}"` : ''}`, text = item.terms?.length ? SceneGlossary.linked(item.text, item.terms) : safe(item.text), css = style.join(';'), same = `${open}>${text}`;
            let label = labelElements.get(same)?.pop();
            if (label) {
                if (label.getAttribute('style') !== css)
                    label.setAttribute('style', css);
            }
            else {
                labelMarkup.innerHTML = `${open} style="${css}">${text}</div>`;
                label = labelMarkup.content.firstElementChild;
            }
            drawn.push(label);
            if (held.has(same))
                held.get(same).push(label);
            else
                held.set(same, [label]);
        }
        labelElements = held;
        const now = host.children;
        if (drawn.length !== now.length || drawn.some((label, k) => now[k] !== label))
            host.replaceChildren(...drawn);
    }
    // The labels the last frame drew, by their markup without their place (drawLabels).
    let labelElements = new Map();
    const labelMarkup = document.createElement('template');
    // What an outline's label names, which decides its place among the labels: an area of the view,
    // an observed line, a trench, or any other feature. The view records it on the layer
    // (``label_role``); a view written before it did names its areas by the areas it declares.
    function labelRole(ov, ring) {
        if (ov.label_role === 'area' || ov.label_role === 'line' || ov.label_role === 'trench' || ov.label_role === 'feature')
            return ov.label_role;
        return (S.focus_areas || []).some(a => a.name === ring.label) ? 'area' : 'feature';
    }
    // The wheel zooms about the drawn point under the cursor; the picker gives true metres, the
    // camera works in displayed ones, so its height takes the vertical exaggeration.
    SceneCamera.install(camera, canvas, document.getElementById('labels'), requestDraw, (x, y) => { drawWaiting(); if (!currentMvp || contextLost)
        return null; const p = pointAt(x, y); return p && [p[0], p[1], p[2] * vexag]; });
    // Which proposed hole tests which body, so its row can say so.
    const hud = document.getElementById('hud');
    const panel = document.getElementById('panel');
    // A slider is drawn as Blueprint draws one, its track filled in the pressed blue up to the
    // handle. Firefox draws that fill itself (::-moz-range-progress); Chrome and Safari have no part
    // for it, so the style fills the track up to the share --fill, which the page keeps on each
    // slider as it is built and moved.
    function fillRange(input) {
        const min = input.min === '' ? 0 : +input.min, max = input.max === '' ? 100 : +input.max, share = max > min ? (+input.value - min) / (max - min) : 0;
        input.style.setProperty('--fill', String(Math.max(0, Math.min(1, share))));
    }
    function fillRanges(root) { root.querySelectorAll('input[type=range]').forEach(fillRange); }
    // Where the browser lets a page draw a list's choices (the style's appearance: base-select), a
    // list shows its choice through a button holding <selectedcontent>, the one part the style can
    // cut short, so a long choice ends in an ellipsis before the list's arrows rather than running
    // under them. Elsewhere the browser shows the list as its own and needs no button.
    function menuLists(root) {
        if (typeof CSS === 'undefined' || !CSS.supports('appearance', 'base-select'))
            return;
        root.querySelectorAll('select').forEach(select => { if (select.querySelector(':scope>button'))
            return; const button = document.createElement('button'); button.className = 'choice'; button.append(document.createElement('selectedcontent')); select.prepend(button); });
    }
    document.addEventListener('input', e => { if (e.target instanceof HTMLInputElement && e.target.type === 'range')
        fillRange(e.target); }, true);
    // Shells grouped by the inversion they came from; the heading names its area and survey. The
    // bodies a deposit-hypotheses run ranked are listed apart, under Deposit hypotheses.
    const blockInfo = {};
    (S.blocks || []).forEach(b => { blockInfo[b.scope] = b; });
    const byScope = {};
    S.bodies.forEach((bd, i) => { if (certaintyOf[i] >= 0 || bd.deposit)
        return; const k = bd.scope || ''; (byScope[k] = byScope[k] || []).push(i); });
    const shellName = SceneInspection.shellName;
    // Where an inversion is headed: its area, or licence-wide where it covers every area.
    function scopeWhere(record) { return record.scope_area ? say(record.scope_area) : record.licence_wide ? say('Licence-wide') : ''; }
    // A shell's or deposit body's name with its area, by its key (body:<i>): the status bar's and the
    // hole sketch's.
    function solidName(key) { const bd = S.bodies[+key.slice(5)]; return shellName(bd) + (scopeWhere(bd) ? ` · ${scopeWhere(bd)}` : ''); }
    // An inversion as a row under its level names it: by its survey and its lines, and by its area
    // only where the row stands outside that area's group.
    function inversionTitle(record, area) {
        const where = area !== null && layerArea(record) === area ? '' : scopeWhere(record);
        const words = [where, record.scope_method && say(record.scope_method)].filter(Boolean).join(' — ') + ('scope_lines' in record && record.scope_lines ? ` (${record.scope_lines})` : '');
        return words || (record.scope && byScope[record.scope] ? scopeTitle(record.scope) : String(record.scope || '').replace(/_/g, ' '));
    }
    // The bands of a deposit body's evidence, strongest first, as the tree heads them; a page
    // written before 30 November 2026 records barren ground ranked first as a band of its own.
    const DEPOSIT_BANDS = [['very strong', 'Very strong evidence'], ['strong', 'Strong evidence'], ['positive', 'Positive evidence'], ['weak', 'Weak evidence'], ['barren', 'Barren ground ranked first']];
    function depositBand(deposit) { return deposit.glow ?? deposit.evidence ?? ''; }
    function scopeTitle(scope, bd = S.bodies[byScope[scope][0]]) { if (bd.scope_area || bd.licence_wide || bd.scope_method)
        return [scopeWhere(bd), bd.scope_method && say(bd.scope_method)].filter(Boolean).join(' — ') + (bd.scope_lines ? ` (${bd.scope_lines})` : ''); const info = blockInfo[scope]; return info ? say(info.title) : scope.replace(/_/g, ' '); }
    // The view records each layer's category. A layer that records none is placed by what it holds:
    // a hung section is an IP line's, a shell goes with the survey its quantity was inverted from.
    const MAGNETIC_QUANTITIES = new Set(['susceptibility', 'mvi_amplitude']);
    function categoryOf(record, kind) {
        if (record.category)
            return record.category;
        if (kind === 'textured')
            return String(record.group || '').startsWith('Surface samples') ? 'geochemistry' : 'ip';
        if (kind === 'body') {
            const quantity = String(record.quantity || '').toLowerCase();
            return MAGNETIC_QUANTITIES.has(quantity) ? 'magnetics' : quantity === 'coincidence' ? 'coincidence' : 'ip';
        }
        return 'context';
    }
    // Geophysics lists each method under a heading of its own: the magnetic models and their sections
    // under Magnetics, the IP lines' sections and the joint 3-D IP models under IP. The
    // volumes a magnetic and a chargeable body both hold belong to neither alone, so they have their own.
    const GEOPHYSICS = [['magnetics', 'Magnetics'], ['ip', 'IP'], ['coincidence', 'Magnetic and chargeable coincidence']];
    // Geology lists a geological map's layers under the headings of its legend, in this order.
    const GEOLOGY_GROUPS = ['Lithology', 'Structural geology', 'Hydrothermal alteration', 'Mineralization', 'Structural controls'];
    // A group's limits are stated only where its members share one stretch; a line or population on
    // its own stretch says so instead of quoting the first member's numbers for all.
    // A section on its shells' fixed scale (``legend.scale``) draws that scale's bar, unless the
    // shells' card above already draws it; while the reader asks for each section's own stretch, its
    // ``stretch_legend`` is its legend.
    // The switch between each section's, and each 3-D model's, own stretch and the shells' scale.
    const stretchSwitch = () => `<div class="entry"><label class="switch"><input type="checkbox" role="switch" id="section-stretch"${sectionStretch ? ' checked' : ''}><span>${escapeHTML(say('Stretch each section'))}</span></label><div><small>${escapeHTML(say(sectionStretch ? "Each section, and each 3-D model's volume, on its own 2nd-98th percentile stretch in its palette's full colour, as the packages draw them." : "Off: every section and volume on the fixed scale its quantity's shells are coloured on, in their colours."))}</small></div></div>`;
    const texturedLegend = (i) => (sectionStretch ? S.textured[i].stretch_legend : undefined) || S.textured[i].legend || {};
    function legendHTML(members, barsDrawn = new Set()) {
        const legends = members.map(texturedLegend), legend = legends[0];
        if (!legend)
            return '';
        let out = '';
        if (legend.scale && SHELL_SCALES[legend.scale]) {
            out += barsDrawn.has(legend.scale) ? `<div><small>${escapeHTML(say('On the same scale as the shells above.'))}</small></div>` : scaleBar(legend.scale, [], -1);
            if (legend.note)
                out += `<div><small>${escapeHTML(say(legend.note))}</small></div>`;
            return out;
        }
        if (legend.classes) {
            const trench = S.textured[members[0]].trench;
            out += legend.classes.filter(c => /^#[0-9a-f]{6}$/i.test(c.colour)).map(c => `<div><span class="sw" style="background:${c.colour}"></span>${escapeHTML(say(c.label))}</div>`).join('');
            if (trench && !trench.proposed)
                out += `<div><small>${escapeHTML(say('Depth'))}: ${escapeHTML(SceneInspection.trenchDimension(trench.depth))}; ${escapeHTML(say('Width'))}: ${escapeHTML(SceneInspection.trenchDimension(trench.width))}</small></div>`;
            return out;
        }
        return stretchHTML(legends);
    }
    /** A stretch's colour bar, its limits where ``legends`` share them, its normalisation, palette and
        note: a section's own stretch, or a 3-D model's (SceneModel.stretch). */
    function stretchHTML(legends) {
        const legend = legends[0];
        if (!legend)
            return '';
        const colours = (legend.colours || []).filter(c => /^#[0-9a-f]{6}$/i.test(c));
        let out = '';
        if (colours.length > 1)
            out += `<div class="ramp" style="background:linear-gradient(to right,${colours.join(',')})"></div>`;
        const shared = legends.every(l => l.minimum === legend.minimum && l.maximum === legend.maximum);
        const limits = shared && legend.minimum != null ? format('{0} to {1} {2}', Number(legend.minimum).toLocaleString('en', { maximumFractionDigits: 3 }), Number(legend.maximum).toLocaleString('en', { maximumFractionDigits: 3 }), say(legend.units || '')) : say('low to high, each on its own stretch');
        out += `<div class="range">${escapeHTML(limits)} · ${escapeHTML(say(legend.normalization || 'linear'))} · ${escapeHTML(legend.palette || '')}</div>`;
        if (legend.note)
            out += `<div><small>${escapeHTML(say(legend.note))}</small></div>`;
        return out;
    }
    // The fixed scales the shells, and the sections drawn on them, are coloured on
    // (color_ramps.SHELL_SCALES): each scale's colours, limits and decade ticks as the pipeline wrote
    // them, and the quantity its bar is headed by.
    const SHELL_SCALES = S.shell_scales || {};
    // A level on a bar, in its scale's unit: three significant figures, and whole numbers from 100.
    const scaleNumber = (value) => value >= 100 ? String(Math.round(value)) : String(Number(value.toPrecision(3)));
    // How near (a share of the bar's length) two level labels over a bar may stand before the later
    // is left a bare tick: about one label's width at the legend's width.
    const LEVEL_LABEL_GAP = 0.12;
    /** The bar of the scale ``name``: its colours evenly from its minimum to its maximum, a tick under
        it at each decade with its value, a tick over it at the level of each shell of ``shells`` with
        that level's value, and a marker at the level of the shell ``marked`` (whose details are open;
        -1 for none). A label that would crowd a nearer one is left out, its tick kept; the marked
        level's label is always written. */
    function scaleBar(name, shells, marked) {
        const scale = SHELL_SCALES[name];
        if (!scale)
            return '';
        const at = (position) => { const p = Math.min(Math.max(position, 0), 1); return `left:${(100 * p).toFixed(2)}%`; };
        const edge = (position) => position < 0.06 ? ' start' : position > 0.94 ? ' end' : '';
        const levels = new Map();
        shells.forEach(i => { const bd = S.bodies[i]; if (Number.isFinite(bd.scale_position) && Number.isFinite(bd.scale_value))
            levels.set(bd.scale_position, bd.scale_value); });
        const markedAt = marked >= 0 && S.bodies[marked]?.scale === name && Number.isFinite(S.bodies[marked].scale_position) ? S.bodies[marked].scale_position : null;
        if (markedAt !== null && !levels.has(markedAt))
            levels.set(markedAt, S.bodies[marked].scale_value);
        const labelled = markedAt === null ? [] : [markedAt];
        [...levels.keys()].sort((a, b) => a - b).forEach(p => { if (labelled.every(q => Math.abs(p - q) >= LEVEL_LABEL_GAP))
            labelled.push(p); });
        const ticks = [...levels].sort((a, b) => a[0] - b[0]).map(([p, value]) => `<span class="level${p === markedAt ? ' marked' : ''}${edge(p)}" style="${at(p)}">${labelled.includes(p) ? `<span>${escapeHTML(scaleNumber(value))}</span>` : ''}</span>`).join('');
        const decades = scale.decades.map(d => `<span class="${edge(d.position).trim()}" style="${at(d.position)}">${escapeHTML(d.text)}</span>`).join('');
        const words = `${format('{0} to {1} {2}', scaleNumber(scale.minimum), scaleNumber(scale.maximum), say(scale.unit))} · ${say('log')} · ${say(scale.palette)}`;
        return `<div class="scale-bar" data-scale="${escapeHTML(name)}" role="img" aria-label="${escapeHTML(words)}">`
            + (levels.size ? `<div class="scale-levels">${ticks}</div>` : '')
            + `<div class="ramp" style="background:linear-gradient(to right,${scale.colours.filter(c => /^#[0-9a-f]{6}$/i.test(c)).join(',')})">${markedAt !== null ? `<span class="scale-marker" style="${at(markedAt)}"></span>` : ''}</div>`
            + `<div class="scale-decades">${decades}</div><div class="range">${escapeHTML(words)}</div></div>`;
    }
    const texturedByCategory = {};
    Object.keys(texturedToggles).forEach(t => { const c = categoryOf(S.textured[texturedToggles[t][0]], 'textured'); (texturedByCategory[c] = texturedByCategory[c] || []).push(t); });
    // The sub-areas the layers are listed under, in the order the view declares its places to go
    // to, then any other area a layer names. A view whose layers name no area lists them flat.
    const AREAS = (() => {
        const named = new Set([...S.bodies, ...(S.textured || []), ...(S.overlays || []), ...(S.drillholes || [])].map(layerArea).filter(Boolean));
        return [...(S.focus_areas || []).map(a => a.name).filter(name => named.delete(name)), ...named];
    })();
    // A category's rows, all of them (area null) or those of one area ('' the licence-wide ones).
    function inArea(record, area) { return area === null || layerArea(record) === area; }
    // A geology layer's row carries a swatch of each of its classes, as its legend entry does.
    function overlayRows(category, area = null, own = () => true) { return (S.overlays || []).map((ov, oi) => [ov, oi]).filter(([ov]) => categoryOf(ov, 'overlay') === category && inArea(ov, area) && own(ov)).map(([ov, oi]) => `<div class="row"><label><input type="checkbox" data-ov="${oi}" ${overlayVisible[oi] ? 'checked' : ''}> ${category === 'geology' ? classSwatches(ov) : ''}${escapeHTML(say(ov.name || ov.title))}</label>${rowActions(`ov:${oi}`)}</div><div id="overlay-status-${oi}" class="grpnote" role="status"></div>`).join(''); }
    function classSwatches(ov) { return ov.classes.slice(0, 8).map(c => `<span class="sw" style="background:rgb(${c.colour.map(v => Math.round(v * 255)).join(',')})" title="${escapeHTML(say(c.label))}"></span>`).join(''); }
    // Each trench a row of its own: its tick and a button to its details, the proposed trenches,
    // the dug trenches and the historical ones each under their heading.
    function trenchKind(m) { const trench = S.textured[m.index].trench; return trench.proposed ? 'proposed' : trench.historical ? 'historical' : 'dug'; }
    // A deposit-body trench is named with its tier, and its class where a hole-value run gave one,
    // as a deposit-body hole is, so it is never read as a target trench.
    function trenchTags(p) {
        if (p?.ground_kind !== 'deposit body')
            return '';
        const tier = ` <small>${escapeHTML(say(SceneInspection.TIER_TAGS['deposit body']))}</small>`;
        return p.trench_class ? `${tier} <small>${escapeHTML(say(SceneInspection.TRENCH_CLASSES[p.trench_class] ?? p.trench_class))}</small>` : tier;
    }
    function trenchRows(area) {
        const own = textured.filter(m => isTrench(m) && (area === null || m.area === area));
        const cloudRows = (m) => CLOUDS.map((_, k) => cloudTrench[k] === m.index ? `<div class="row trench-cloud"><label><input type="checkbox" data-cloud="${k}" ${cloudShown[k] ? 'checked' : ''}> ${escapeHTML(say('Drone point cloud'))}</label></div>` : '').join('');
        const row = (m) => `<div class="row"><label><input type="checkbox" data-tx="${escapeHTML(m.toggle)}" aria-label="${escapeHTML(m.name)}" ${texturedVisible[m.toggle] ? 'checked' : ''}></label> <button type="button" data-inspect="trench:${m.index}">${escapeHTML(m.name)}</button>${trenchTags(S.textured[m.index].trench.proposed)}</div>${cloudRows(m)}`;
        return [['Proposed trenches', 'proposed'], ['Dug trenches', 'dug'], ['Historical trenches', 'historical']].map(([heading, kind]) => {
            const members = own.filter(m => trenchKind(m) === kind);
            return members.length ? `<div class="grp">${escapeHTML(say(heading))}</div>` + members.map(row).join('') : '';
        }).join('');
    }
    function texturedRows(category, area = null) { return (texturedByCategory[category] || []).filter(t => area === null || textured[texturedToggles[t][0]].area === area).map(t => `<div class="row"><label><input type="checkbox" data-tx="${escapeHTML(t)}" ${texturedVisible[t] ? 'checked' : ''}> ${escapeHTML(say(textured[texturedToggles[t][0]].group))} (${texturedToggles[t].length})</label>${rowActions(`tx:${t}`)}</div>`).join(''); }
    // Every group, sub-group and list of further thresholds opens closed (the owner's request of 23
    // November 2026); one the reader opens or closes stays so while the page is in use, through a
    // change of language that rebuilds the tree.
    const groupOpen = {};
    // The layer ticks a group switches, the same found in a group's markup, and the selector that
    // finds a tick again once the tree is rebuilt.
    const LAYER_TICKS = 'input[data-i],input[data-g],input[data-ov],input[data-tx],input[data-holes],input[data-proposed],input#bnd';
    const HOLDS_LAYER = /<input[^>]*(?:data-(?:i|g|ov|tx|holes|proposed)="|id="bnd")/;
    // A group of the layer tree, drawn as a node of Blueprint's tree (the owner's decision of 4
    // December 2026): a heading that folds, with the tick that switches its layers and how many of
    // them are shown, "3 of 12", after its name (syncGroups). A group holding no layer tick (only
    // notes, such as a model with no shell at any declared level, or controls that are not layers)
    // has no tick of its own, since it would switch nothing. Display (``aids``) has neither tick nor
    // count: it holds the view's own aids, the licence boundary and the sub-areas among them, and a
    // tick there would switch those two alone. The count is drawn from the heading's data-count, so
    // the heading's own text stays its name.
    function group(id, title, content, kind = '') {
        if (!content)
            return '';
        const name = escapeHTML(say(title));
        const tick = kind !== 'aids' && HOLDS_LAYER.test(content) ? `<input type="checkbox" data-group-switch aria-label="${name}">` : '';
        return `<details class="layer-group${kind ? ' ' + kind : ''}" id="${id}"${groupOpen[id] ? ' open' : ''}><summary>${tick}<span class="title">${name}</span></summary>${content}</details>`;
    }
    // Inside a category, one collapsible group per area that has layers there, then the licence-wide
    // group.
    function areaGroups(category, rows) {
        if (!AREAS.length)
            return rows(null);
        return [...AREAS, ''].map((area, k) => group(`${category}-area-${k}`, area || 'Licence-wide', rows(area), 'area-group')).join('');
    }
    // How an area is named in an id of the tree: every area, one of the view's, or licence-wide.
    function areaKey(area) { return area === null ? 'all' : area === '' ? 'licence' : `a${AREAS.indexOf(area)}`; }
    function tickSelector(control) { return control.id ? '#' + control.id : ['i', 'g', 'ov', 'tx', 'holes', 'proposed', 'cloud'].filter(key => control.dataset[key] != null).map(key => `input[data-${key}="${control.dataset[key]}"]`)[0]; }
    // A group's tick is on where every layer in it is shown, off where none is, and shows a dash
    // where some are (Blueprint's indeterminate checkbox). Pressing it while any of its layers is
    // shown hides them and remembers which they were; pressing it while none is shows those again,
    // or, when it remembers none, all of them. Ticking a layer yourself forgets what the groups
    // holding it remembered.
    const areaMemory = {};
    function groupLayers(details) { return Array.from(details.querySelectorAll(LAYER_TICKS)); }
    function switchGroup(details) {
        const ticks = groupLayers(details), shown = ticks.filter(t => t.checked);
        let chosen = shown, on = false;
        if (shown.length)
            areaMemory[details.id] = shown.map(tickSelector);
        else {
            const remembered = ticks.filter(t => (areaMemory[details.id] || []).includes(tickSelector(t)));
            delete areaMemory[details.id];
            chosen = remembered.length ? remembered : ticks;
            on = true;
        }
        // Each layer is switched through its own tick, as a click would, and the view drawn once.
        switchingArea = true;
        for (const t of chosen) {
            t.checked = on;
            t.dispatchEvent(new Event('change'));
        }
        switchingArea = false;
        syncGroups();
        updateLegend();
        draw();
    }
    function syncGroups() {
        hud.querySelectorAll('details.layer-group:not(.aids)').forEach(details => {
            const summary = details.querySelector(':scope>summary');
            if (!summary)
                return;
            const ticks = groupLayers(details), shown = ticks.filter(t => t.checked).length, tick = summary.querySelector(':scope>input[data-group-switch]');
            if (ticks.length)
                summary.dataset.count = format('{0} of {1}', shown, ticks.length);
            else
                delete summary.dataset.count;
            if (tick) {
                tick.checked = shown > 0 && shown === ticks.length;
                tick.indeterminate = shown > 0 && shown < ticks.length;
            }
        });
    }
    let groupsStale = false;
    function syncGroupsSoon() { if (groupsStale)
        return; groupsStale = true; queueMicrotask(() => { groupsStale = false; syncGroups(); }); }
    // The tree hears every change of a tick in it, in the capture phase, so it hears the change
    // events the page sends a tick, which do not bubble: a group's tick switches its group, and a
    // layer's tick, once the change is done, updates every group's tick and count and, ticked
    // by the reader, makes the groups holding it forget what they remembered.
    hud.addEventListener('change', event => {
        const target = event.target;
        if (!(target instanceof HTMLInputElement))
            return;
        if (target.matches('input[data-group-switch]')) {
            const details = target.closest('details');
            if (details)
                switchGroup(details);
            return;
        }
        if (!target.matches(LAYER_TICKS))
            return;
        if (!switchingArea)
            for (let details = target.closest('details'); details; details = details.parentElement?.closest('details') ?? null)
                delete areaMemory[details.id];
        syncGroupsSoon();
    }, true);
    // The arrow keys move through the tree as through Blueprint's: down and up to the next and the
    // last heading or control shown, right to open a group or into it, left to fold a group or out to
    // the group holding it. A list or a slider keeps its own arrows.
    function treeItems() { return Array.from(hud.querySelectorAll('summary,input,button,select')).filter(item => item.getClientRects().length > 0); }
    hud.addEventListener('keydown', event => {
        if (event.altKey || event.ctrlKey || event.metaKey || !event.key.startsWith('Arrow'))
            return;
        const at = event.target;
        if (at.matches('select,input[type=range],input[type=search],input[type=text]'))
            return;
        const items = treeItems(), k = items.indexOf(at), summary = at.closest('summary'), details = at.closest('details');
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            const next = k < 0 ? null : items[k + (event.key === 'ArrowDown' ? 1 : -1)];
            if (next) {
                next.focus();
                event.preventDefault();
            }
            return;
        }
        if (event.key === 'ArrowRight' && summary && details) {
            if (!details.open)
                details.open = true;
            else
                items.find(item => details.contains(item) && !summary.contains(item))?.focus();
            event.preventDefault();
        }
        if (event.key === 'ArrowLeft' && details) {
            if (summary && details.open)
                details.open = false;
            else
                (summary ? details.parentElement?.closest('details') : details)?.querySelector(':scope>summary')?.focus();
            event.preventDefault();
        }
    });
    // The notes and qualifications live behind the About button, word for word in the page's language.
    function qualifications() {
        let html = '';
        const note = (text) => `<div class="grpnote">${escapeHTML(text)}</div>`;
        for (const text of S.scene_notes || [])
            html += `<div class="grpnote" data-scene-note>${escapeHTML(say(text))}</div>`;
        if (localHole)
            html += `<div class="grpnote"><b>${escapeHTML(say('LOCAL metres; no licence or model alignment.'))}</b> ${escapeHTML(S.coordinate_basis)}<br>${escapeHTML(say('Point pXRF observations are not interval grades; logged lengths are not true widths. Path and display extent are assumptions or recorded log coverage, not an end-of-hole declaration.'))}</div>`;
        if (TER && TER.display_fallback)
            html += note(format('Terrain support: {0} of {1} grid nodes within source coverage, {2} of them read between source cells; {3} nodes outside it filled for display, and the cells touching them not drawn. Display terrain is not planning evidence.', TER.observed_valid.filter(Boolean).length, TER.nx * TER.ny, (TER.derived_interpolated || []).filter(Boolean).length, TER.display_fallback.filter(Boolean).length));
        if (TER)
            html += note(format('Terrain: {0}–{1} m elevation', TER.min.toFixed(0), TER.max.toFixed(0)));
        if (!localHole)
            html += note(say("The status bar names what is drawn nearest the eye under the pointer: the terrain, a shell or body with its area, a geological surface, a trench or a drill hole by its id, and on a section cut through a 3-D model the value of the model cell holding the point. An IP line's section and a sample layer carry only their colours on the page, so the bar names them as an image."));
        html += note(say("The page's address records the view (the camera, the vertical exaggeration, the language, the panel open and the layers shown), so a copy of it, or Copy link, opens the same view on another reader's page; it follows the view as it changes without adding to the browser's history."));
        Object.keys(byScope).forEach(scope => { const info = blockInfo[scope]; if (info)
            html += `<div class="grpnote"><b>${escapeHTML(say(info.title))}</b><br>${escapeHTML(say(info.facts))}</div>`; });
        (S.blocks || []).filter(b => !byScope[b.scope]).forEach(b => { html += `<div class="grpnote"><b>${escapeHTML(say(b.title))}</b><br>${escapeHTML(say(b.facts))} ${escapeHTML(say(b.note || 'Too few lines to invert on their own, so this block has no bodies.'))}</div>`; });
        if (S.bodies.length)
            html += note(say('Shells show alternative thresholds of each model. Flat caps can mark the terrain or model limits.'));
        const judgedBases = [...new Set(S.bodies.filter(b => b.inside_doi_basis).map(b => say(b.inside_doi_basis)))];
        if (judgedBases.length)
            html += note(format("Each shell and body is drawn as the surface where its model's values as inverted cross its level between the cell centres, nothing smoothed, or as the cells that hold it while Show bodies as blocks is on: solid inside the depth of investigation ({0}, the levels the holes are judged at), ground outside the run's footprint counted as unresolved, and faint, at {1} %, beyond it, since the readings constrain that ground too weakly to draw a body there. The share inside is the share of its cells, and a shell that lies wholly beyond it says so in its list. Each shell's details keep its run's qualification. {2}", judgedBases.join('; '), Math.round(100 * FAINT_BEYOND), floorNote()));
        if (geoMeshes.length)
            html += note(say("The drill runs' modelled fault surfaces, drawn solid, are listed under Geology, Structural geology."));
        if (S.bodies.some(bd => (bd.depth_to_top_m ?? 0) > 0))
            html += note(say(DROPPER_NOTE));
        return html + displayNotes(note);
    }
    // How the depth-to-top droppers are drawn (bodyTop), in one note.
    const DROPPER_NOTE = "Depth-to-top droppers, under Display and off when the page opens, are drawn from every shell, deposit body and coincidence volume shown: from the middle of the top face of its cell that lies least far below the ground up to the ground, labelled with its depth to top counted on its cells, a deposit body's after its name; a body whose top is at the ground has none. With Label every anomaly body off, a deposit body too weak to glow is labelled only while the pointer is over it or its details are open.";
    // How the lines (SceneLines), the holes and focus are drawn, in one note.
    const LOOK_NOTE = "Presentation only: every line keeps one width on the screen: the licence boundary a thin black line and the sub-areas' outlines a thin dashed black one, neither cased, then, each narrower than the one before and with a dark casing, the survey lines and the tracks and routes; a stretch of a line the ground or a body hides is not drawn; a snapshot draws a line as many times wider as its picture is larger. A drill hole is a line of one width on the screen however near it is. Focus, in a body's details, glides to the body, fades the rest, and opens the ground above it; Esc leaves.";
    // What the page does to show the data that changes no value: each note says so.
    function displayNotes(note) {
        let html = '';
        if (S.bodies.length || (S.geology || []).length)
            html += note(say("Presentation only: bodies, shells and geological surfaces are lit by a key light from the viewer's upper right, a lighter sky above and a darker ground below, added in linear colour; a face lit head-on shows its legend colour, within 1.4 CIEDE2000. Sections, samples and holes are drawn unlit in their legends' colours."));
        if (S.bodies.some(bd => bd.surface))
            html += note(say("Presentation only: each shell and body is drawn as the surface where its model's values cross its level, the values taken to change in a straight line between the centres of neighbouring cells. Nothing is smoothed, so the surface holds exactly the centres of the cells that reach the level, each piece of them a surface of its own, and each triangle is lit flat by its own normal. Show bodies as blocks, under Display, draws the model's cells as inverted instead, each cell that reaches the level a whole block; the volumes, depths and dimensions are counted on those cells either way."));
        if (!localHole)
            html += note(say("Presentation only: the overview map, a panel the bar along the left edge opens, shows the licence, its sub-areas and IP lines in plan, north up, at one scale east and north, with the camera, the ground it sees and the point it looks at; a click on it moves that point there."));
        if (S.bodies.length || (S.geology || []).length)
            html += note(say("Presentation only: Isolate, in a shell's or a geological surface's details or by right-clicking or long-pressing a shell, draws every other shell and surface as a faint ghost, each surface at 12 % opacity (a closed shell seen through both its sides about 23 %), which cannot be picked; sections, holes and labels stay as they are. Show all or Esc ends it."));
        html += note(say(LOOK_NOTE));
        html += note(say("Presentation only: the labels give way to one another so that none covers another: the sub-areas' names first, then the deposit bodies', the lines' and every other feature's, the coordinates last, each moved beside what it names where its own place is taken, and left out where there is no room until the camera gives it some. Every deposit body's name is always written: where no clear place is left it is written over the labels there, but not under a panel, where it could not be read. The name of a body whose run ranks barren ground first takes its place after the others'. A line's or a feature's name shows once it is drawn wide enough on the screen to carry it. A deposit body's label gives its rank, its leading deposit model's short name, that model's weighted support ratio against barren ground (SR) and its band of evidence; the weights of that model and of barren ground, and whether its run ranks barren ground first, are on the card the pointer shows over the body and in its details, and its full name and what its model and band mean are on the label's hover."));
        if (TER)
            html += note(format("Presentation only: the ground is the terrain, drawn in grey and lit from the north-west as a hillshade is. The ground opacity, under Display, fades the whole ground alike: at 100 % the ground is opaque where nothing else is drawn on the same line of sight, lower down it is drawn see-through at that opacity, and at 0 it is not drawn at all, so whatever lies beneath it shows whole. Over the shells, sections, surfaces and holes beneath or above it the ground is drawn at {0} % of the ground opacity, so they show through it even at 100 %.", Math.round(100 * groundOverSolids)));
        if (PICTURES.some(isPhoto))
            html += note(say("Presentation only: the satellite image, under Ground, is laid on the terrain over its own extent and lit by the same sun as the grey relief, in linear light over the light flat ground receives, as the packages shade their satellite backgrounds: flat ground keeps the picture's colours, a slope turned to the sun brightens and one turned away darkens, so the relief still reads. Close up each of its pixels is a block of its own colour, never blended with its neighbours, as a model's cells are; far off they are averaged; the ground beyond it, and wherever it holds no value, is grey. It fades with the ground."));
        if (PICTURES.some(record => !isPhoto(record)))
            html += note(say("The magnetic grids under Ground are data, not pictures: each one switched on is laid over the satellite image or the grey relief at its own opacity, each of its cells a block of its own colour on the colour scale the magnetics package draws it on, never blended with its neighbours, and lit by the same sun as the relief, so at full opacity its colours are the bar's on flat ground. Where its run marked a merged cell inferred, and beyond the grid, what lies beneath it shows."));
        if ((S.overlays || []).some(ov => ov.fill))
            html += note(say("Presentation only: a geological map's areas are filled on the ground in their classes' colours, each edged by a thin line, and fade with the ground."));
        if (textured.some(m => m.marker))
            html += note(format("Presentation only: far off, the sample markers grow about their ground points until the smallest is {0} pixels across, those above a population's fence growing as much and staying the larger, so that a licence-wide view shows every sample; close up each is drawn at its own size.", MARKER_PX));
        if (textured.some(m => !isTrench(m)))
            html += note(say("Presentation only: a section's picture is drawn pixel by pixel as its note says it was made, each pixel a block of its own colour never blended with its neighbours. Far off, where several pixels fall in one pixel of the screen, it is drawn from levels each the average of the one above, so that a licence-wide view does not show one pixel in many for each pixel of the screen; a class picture is never averaged."));
        if (S.bodies.length || (S.textured || []).length || (S.geology || []).length)
            html += note(say("Presentation only: the corners of the shells, sections and sample markers are stored in steps of at most 5 cm within each one's box, so none is drawn more than 2.5 cm from where it was computed; the models' cells and the runs' records stay the data."));
        return html;
    }
    // The layer tree, rebuilt from the view's state whenever the language changes.
    function buildHud() {
        hud.querySelectorAll('details.layer-group').forEach(d => { groupOpen[d.id] = d.open; });
        loadMarks = '';
        const filtering = document.activeElement?.id === 'layer-filter';
        // The tree is written in the other language too, so the filter finds a layer by either name.
        const other = SceneI18n.during(SceneI18n.language === 'mn' ? 'en' : 'mn', treeHtml);
        // The filter heads the tree and the loading note stands at its foot, held at the panel's bottom
        // edge while the tree scrolls, so its coming and going moves no row of the tree.
        hud.innerHTML = filterBox() + treeHtml() + `<div id="layer-filter-empty" class="non-ideal" role="status" data-filter-keep hidden><scene-icon name="search"></scene-icon><b>${escapeHTML(say('No layer matches'))}</b><span>${escapeHTML(say('Try another name, in English or in Mongolian.'))}</span></div>`
            + '<div id="layer-status" class="grpnote" role="status" data-filter-keep></div>';
        nameInOtherLanguage(other);
        wireHud();
        wireFilter(filtering);
    }
    // The layer tree's rows and groups, in the page's language, from the view's state.
    function treeHtml() {
        let html = '';
        // The holes the drill calculations designed head the tree: each area's with a switch, each hole
        // by its id, rank and class, a click away from its details.
        const proposedRows = (area) => {
            const own = holes.map((o, i) => ({ o, i })).filter(({ o }) => o.kind === 'proposed' && (area === null || layerArea(o.h) === area));
            if (!own.length)
                return '';
            const key = area ?? layerArea(own[0].o.h);
            return `<div class="row"><label><input type="checkbox" data-proposed="${escapeHTML(key)}" ${proposedAreaOn[key] !== false ? 'checked' : ''}> ${escapeHTML(say('Proposed holes'))} (${own.length})</label></div>`
                + own.map(({ o, i }) => { const p = o.h.proposal; return `<div class="row proposed-hole">${proposedSwatch(p)}<button type="button" data-inspect="hole:${i}">${escapeHTML(SceneInspection.marked(o.h.id, p?.site_flag))}</button> #${p?.rank ?? ''} <small>${escapeHTML(say(SceneInspection.PROPOSED_CLASSES[SceneInspection.proposedClass(p)]))}</small>${p?.tier && p.tier !== 'target' ? ` <small>${escapeHTML(say(SceneInspection.TIER_TAGS[p.tier]))}</small>` : ''}</div>`; }).join('');
        };
        // The drill calculations' target regions follow their holes.
        if (holes.some(o => o.kind === 'proposed') || (S.overlays || []).some(ov => categoryOf(ov, 'overlay') === 'targeting'))
            html += group('layers-proposed', 'Proposed drill holes', areaGroups('layers-proposed', area => proposedRows(area) + overlayRows('targeting', area)));
        // The bodies a deposit-hypotheses run ranked follow, by the band of their evidence, strongest
        // first, then by area, each area's in their rank order (the owner's decision of 4 December
        // 2026), every one a tick of its own, every one shown when the page opens
        // (scene_deposits.OPENING_RULE). Each is marked by a dot in its leading deposit model's colour,
        // as its label is, beside its name, which names that model; the kind of body after it names
        // what its fill says. A body its run ranks in no area of the view's is listed under the area
        // whose survey made it (scene_deposits.deposit_bodies), after that area's own bodies, its row
        // saying where it is ranked, since its rank counts among other bodies than theirs.
        const depositRows = (band) => (area) => {
            const own = S.bodies.map((bd, i) => ({ bd, i })).filter(({ bd }) => bd.deposit && depositBand(bd.deposit) === band && inArea(bd, area));
            const away = (d) => area && d.area !== area ? 1 : 0;
            return own.sort((a, b) => away(a.bd.deposit) - away(b.bd.deposit) || a.bd.deposit.rank - b.bd.deposit.rank || a.i - b.i).map(({ bd, i }) => {
                const model = modelColour(i), c = (model ?? bd.colour).map(v => Math.round(v * 255)), d = bd.deposit;
                const ranked = away(d) ? ' · ' + (d.area ? format('ranked in {0}', say(d.area)) : say('ranked outside the detail areas')) : '';
                return `<div class="layer-row"><label class="shell"><input type="checkbox" data-i="${i}" ${visible[i] ? 'checked' : ''}><span class="sw${model ? ' dot' : ''}" style="background:rgb(${c.join(',')})"></span>${escapeHTML(shellName(bd))} <small>${escapeHTML(SceneInspection.depositSource(d) + ranked)}</small></label>${rowActions(`body:${i}`)}</div>`;
            }).join('');
        };
        if (S.bodies.some(bd => bd.deposit)) {
            const recorded = new Set(S.bodies.flatMap(bd => bd.deposit ? [depositBand(bd.deposit)] : []));
            const bands = [...DEPOSIT_BANDS, ...[...recorded].filter(band => !DEPOSIT_BANDS.some(([known]) => known === band)).map((band) => [band, band || 'Unknown'])];
            html += group('layers-deposits', 'Deposit hypotheses', bands.map(([band, title], k) => group(`layers-deposits-band-${k}`, title, areaGroups(`layers-deposits-band-${k}`, depositRows(band)), 'band-group')).join(''));
        }
        const nhist = holes.filter(o => o.kind === 'historical').length;
        let drilling = localHole ? `<div class="grpnote"><b>${escapeHTML(say('LOCAL metres · no geospatial alignment'))}</b></div>` : '';
        drilling += '<div id="drill-log-controls"></div>';
        const holeCount = (own) => { const recorded = own.filter(o => o.kind !== 'proposed').length, proposed = own.length - recorded; return `${escapeHTML(say('Drill holes'))}: ${recorded} ${escapeHTML(say('recorded'))}${proposed ? ` / ${proposed} ${escapeHTML(say('proposed'))}` : ''}`; };
        if (tracedHoles && !AREAS.length)
            drilling += `<div class="row"><label><input id="hol" type="checkbox" ${showHoles ? 'checked' : ''}> ${holeCount(holes.filter(o => o.kind !== 'proposed'))}</label></div>`;
        if (nhist && tracedHoles)
            drilling += `<div class="row"><label><input id="hlab" type="checkbox" ${labelHistorical ? 'checked' : ''}> ${escapeHTML(say('Label historical holes'))}</label></div>`;
        drilling += areaGroups('layers-drilling', area => {
            const own = area === null || !tracedHoles ? [] : holes.filter(o => layerArea(o.h) === area && o.kind !== 'proposed');
            return (area !== null && own.length ? `<div class="row"><label><input type="checkbox" data-holes="${escapeHTML(area)}" ${holeAreaOn[area] ? 'checked' : ''}> ${holeCount(own)}</label></div>` : '') + overlayRows('drilling', area) + trenchRows(area);
        });
        if (drillLogData.unlocated_hole_indices.length)
            drilling += `<div class="grpnote">${escapeHTML(say('No display trajectory: collar or trajectory coordinates are incomplete. Inspect source records:'))} ${drillLogData.unlocated_hole_indices.map(i => `<button type="button" data-inspect="hole:${i}">${escapeHTML(S.drillholes[i].id)}</button>`).join(' ')}</div>`;
        html += group('layers-drilling', 'Drilling', drilling);
        let geo = '';
        // Each inversion lists every level of each of its quantities, one of them shown at a time. A
        // shell under its level's group is named by its inversion, with its level after it where the
        // group's name does not give it.
        // A shell's certain core and widest extent, each a row under it, its swatch as faint as it is drawn.
        const certaintyRows = (shell) => S.bodies.map((bd, i) => ({ bd, i })).filter(({ i }) => certaintyOf[i] === shell).map(({ bd, i }) => {
            const c = bd.colour.map(v => Math.round(v * 255));
            return `<div class="layer-row"><label class="shell"><input type="checkbox" data-i="${i}" ${visible[i] ? 'checked' : ''}><span class="sw" style="background:${swatchBackground(c, !!meshes[i].stripes)};opacity:${FAINT_ENSEMBLE}"></span>${escapeHTML(say(CERTAINTY_ROWS[bd.certainty || ''] ?? bd.name))}</label>${rowActions(`body:${i}`)}</div>`;
        }).join('');
        const shellRow = (i, named = shellName(S.bodies[i]), level = '') => {
            const bd = S.bodies[i];
            const c = bd.colour.map(v => Math.round(v * 255));
            const inside = bd.inside_doi_fraction;
            const facts = level ? [escapeHTML(level)] : [];
            if (inside != null && isFinite(inside))
                facts.push(inside > 0 ? `${(100 * inside).toFixed(0)}% ${escapeHTML(say('within the depth of investigation'))}` : escapeHTML(say('wholly beyond the depth of investigation; drawn faint')));
            else {
                if (bd.depth_to_top_m != null && isFinite(bd.depth_to_top_m))
                    facts.push(escapeHTML(format('top {0} m below ground', bd.depth_to_top_m.toFixed(0))));
                if (bd.doi_constrained_fraction != null && isFinite(bd.doi_constrained_fraction))
                    facts.push(escapeHTML(format(bd.doi_basis === 'sensitivity' ? 'within sensitivity DOI {0}%' : 'within DOI {0}%', (100 * bd.doi_constrained_fraction).toFixed(0))));
            }
            return `<div class="layer-row"><label class="shell"><input type="checkbox" data-i="${i}" ${visible[i] ? 'checked' : ''}><span class="sw" style="background:${swatchBackground(c, !!meshes[i].stripes)}"></span>${escapeHTML(named)}${facts.length ? ` <small>${facts.join(' · ')}</small>` : ''}</label>${rowActions(`body:${i}`)}</div>` + certaintyRows(i);
        };
        // A method's shells in an area, by level (the owner's decision of 4 December 2026): each level
        // a group of its own holding every inversion's shell at it, so ticking a level's group shows the
        // area at that level, each shell named by its inversion, and a declared level an inversion has
        // no shell at said under the level, in the shell's place. Two inversions that would read alike
        // under one level are told apart by their runs. Coincidences, one volume to a pair of models,
        // are listed as they are.
        const models = (method, area) => {
            const own = Object.values(byScope).flat().filter(i => categoryOf(S.bodies[i], 'body') === method && inArea(S.bodies[i], area));
            const absent = (S.absent_shells || []).filter(a => categoryOf(a, 'body') === method && inArea(a, area));
            if (!own.length && !absent.length)
                return '';
            const heading = `<div class="grp">${escapeHTML(say('3-D models'))}</div>`;
            if (method === 'coincidence')
                return heading + own.map(i => shellRow(i)).join('');
            const levels = new Map();
            const into = (record, row, shell = record) => { const [key, title] = SceneInspection.levelGroup(shell); const level = levels.get(key) || { title, members: [] }; level.members.push({ record, row }); levels.set(key, level); };
            own.forEach(i => { const bd = S.bodies[i]; into(bd, named => shellRow(i, named, SceneInspection.levelGroup(bd)[1] === shellName(bd) ? '' : shellName(bd))); });
            absent.forEach(a => into(a, named => `<div class="grpnote">${escapeHTML(format('{0}: no shell at this level', named))}</div>`, { quantity: a.quantity, level_kind: 'absolute', level: a.level, unit: a.unit }));
            return heading + [...levels.values()].map(({ title, members }, k) => {
                const named = members.map(({ record }) => inversionTitle(record, area));
                const rows = members.map(({ record, row }, m) => row(named.filter(name => name === named[m]).length > 1 && record.run_id ? `${named[m]} · ${record.run_id}` : named[m])).join('');
                return group(`layers-${method}-${areaKey(area)}-level-${k}`, title, rows, 'level-group');
            }).join('');
        };
        const sections = (method, area) => { const rows = texturedRows(method, area); return rows && `<div class="grp">${escapeHTML(say('Sections'))}</div>${rows}`; };
        // Under Magnetics are the models' shells; the anomaly bodies cut from them are under Deposit
        // hypotheses, which a reader finding the shells hidden at opening took for the magnetics being
        // off (17 December 2026), so the group says where they are.
        const bodiesFrom = (method) => S.bodies.some(bd => bd.deposit && bd.deposit.method === (method === 'magnetics' ? 'magnetic' : 'electrical'));
        const whereBodies = (method, rows) => rows && bodiesFrom(method) ? `<div class="tree-note">${escapeHTML(say(method === 'magnetics' ? 'The magnetic anomaly bodies cut from these models are under Deposit hypotheses; listed here are the models themselves.' : 'The IP anomaly bodies cut from these models are under Deposit hypotheses; listed here are the models themselves.'))}</div>${rows}` : rows;
        for (const [method, title] of GEOPHYSICS)
            geo += group(`layers-${method}`, title, whereBodies(method, areaGroups(`layers-${method}`, area => models(method, area) + sections(method, area) + overlayRows(method, area))), 'method-group');
        html += group('layers-geophysics', 'Geophysics', geo);
        // Geology, its groups in the order of a geological map's legend, each by area. The view's
        // geology surfaces, the drill runs' modelled faults (interpretation_scene.modelled_faults, the
        // one source of them, which records no other kind), are listed under Structural geology.
        const faultRows = (area) => area || !geoMeshes.length ? '' : `<div class="grp">${escapeHTML(say('Modelled fault surfaces'))}</div>` + geoMeshes.map((m, i) => { const c = m.colour.map(v => Math.round(v * 255)); return `<div class="layer-row"><label class="row"><input type="checkbox" data-g="${i}" ${geoVisible[i] ? 'checked' : ''}><span class="sw" style="background:rgb(${c[0]},${c[1]},${c[2]})"></span>${escapeHTML(m.name)}</label>${rowActions(`geology:${i}`)}</div>`; }).join('');
        const geology = (name) => (area) => overlayRows('geology', area, ov => (ov.geology_group || 'Geology') === name) + (name === 'Structural geology' ? faultRows(area) : '');
        const geologyGroups = [...new Set([...GEOLOGY_GROUPS, ...(S.overlays || []).filter(ov => categoryOf(ov, 'overlay') === 'geology').map(ov => ov.geology_group || 'Geology')])];
        html += group('layers-geology', 'Geology', geologyGroups.map((name, k) => group(`layers-geology-${k}`, name, areaGroups(`layers-geology-${k}`, geology(name)), 'method-group')).join(''));
        html += group('layers-geochemistry', 'Geochemistry', areaGroups('layers-geochemistry', area => texturedRows('geochemistry', area) + texturedRows('other', area)));
        // What is laid on the ground: the satellite picture or the grey relief alone, one at a time, and
        // over it each magnetic grid switched on, with its own opacity. Ground has no tick of its own,
        // since its choices are not layers to switch together.
        if (PICTURES.length) {
            const choice = (id, k, text, small) => `<div class="row"><label><input id="${id}" type="radio" name="ground-picture" ${pictureChosen === k ? 'checked' : ''}> ${escapeHTML(text)}${small ? ` <small>${escapeHTML(small)}</small>` : ''}</label></div>`;
            const photos = PICTURES.map((record, k) => isPhoto(record) ? choice(`pic-${k}`, k, pictureTitle(record), pictureDate(record)) : '').join('');
            const grids = PICTURES.map((record, k) => isPhoto(record) ? '' : `<div class="row"><label><input id="pic-${k}" type="checkbox" data-pic-grid="${k}" ${gridShown[k] ? 'checked' : ''}> ${escapeHTML(pictureTitle(record))} <small>${escapeHTML(say(record.survey || ''))}</small></label></div>`
                + `<label class="layer-alpha" id="pic-alpha-${k}"${gridShown[k] ? '' : ' hidden'}>${escapeHTML(say('Opacity'))} <input type="range" min="0.05" max="1" step="0.05" value="${gridOpacity[k]}" data-pic-alpha="${k}"></label>`).join('');
            html += group('layers-ground', 'Ground', photos + choice('pic-none', -1, say('Grey relief'), '') + (grids && `<div class="grp">${escapeHTML(say('Magnetic grids over the ground'))}</div>${grids}`));
        }
        // The licence's own frame, its boundary and its sub-areas' outlines (the outline layers of no
        // other part of the tree), is shown or hidden under Display with the view's other aids.
        const boundary = (S.boundary || []).length && !localHole ? `<div class="row"><label><input id="bnd" type="checkbox" ${showBoundary ? 'checked' : ''}> ${escapeHTML(say('Licence boundary'))}</label></div>` : '';
        let display = `<div class="row"><label>${escapeHTML(say('Vertical exaggeration'))} <input id="vex" type="range" min="1" max="4" step="0.1" value="${vexag}"></label></div>`;
        if (S.bodies.length)
            display += `<div class="row"><label>${escapeHTML(say('Opacity of bodies and shells'))} <input id="body-alpha" type="range" min="0.05" max="1" step="0.05" value="${bodyAlpha}"></label></div>`;
        if (S.bodies.some(bd => bd.surface))
            display += `<div class="row"><label title="${escapeHTML(say("On: every shell and body is drawn as its model's cells as inverted, each cell whose value reaches its level a whole block. Off: as the surface where its model's values cross its level between the cell centres, nothing smoothed."))}"><input id="body-blocks" type="checkbox" ${bodiesAsBlocks ? 'checked' : ''}> ${escapeHTML(say('Show bodies as blocks'))} (${escapeHTML(say('raw, true cells'))})</label></div>`;
        if (GROUND_CELLS > 0)
            display += `<div class="row"><label>${escapeHTML(say('Ground opacity'))} <input id="alp" type="range" min="0" max="1" step="0.05" value="${groundOpacity}"></label></div>`;
        if (S.bodies.some((_, i) => modelColour(i)))
            display += `<div class="row"><label title="${escapeHTML(say("Off: each deposit-hypothesis body is filled in the colour of the quantity it was found in, and its leading deposit model's colour is the dot on its label."))}"><input id="by-model" type="checkbox" ${colourByModel ? 'checked' : ''}> ${escapeHTML(say('Colour bodies by deposit model'))}</label></div>`;
        if (S.bodies.some(bd => bd.deposit))
            display += `<div class="row"><label title="${escapeHTML(say("Off when the page opens: a body too weak to glow is named only while the pointer is over it or its details are open. On: every deposit-hypothesis body is named, whatever its support ratio."))}"><input id="label-all" type="checkbox" ${labelEverything ? 'checked' : ''}> ${escapeHTML(say('Label every anomaly body'))}</label></div>`;
        display += boundary + overlayRows('context');
        display += `<div class="row"><label><input id="grd" type="checkbox" ${showGround ? 'checked' : ''}> ${escapeHTML(say(localHole ? 'Relative origin grid (not ground)' : 'Ground grid and coordinates'))}</label></div>`;
        if (floorGrid)
            display += `<div class="row"><label title="${escapeHTML(floorNote())}"><input id="flr" type="checkbox" ${showFloor ? 'checked' : ''}> ${escapeHTML(say('Floor'))}: ${escapeHTML(say('RL'))} ${FLOOR_RL.toFixed(0)}</label></div>`;
        display += `<div class="row"><label><input id="dep" type="checkbox" ${showDepths ? 'checked' : ''}> ${escapeHTML(say('Depth-to-top droppers'))}</label></div>`;
        display += `<div class="row"><label title="${escapeHTML(say('On: the camera glides to a body it focuses on and back. Off, as when the computer asks for reduced motion: it moves there at once.'))}"><input id="motion" type="checkbox" ${cameraMotion ? 'checked' : ''}> ${escapeHTML(say('Animate camera moves'))}</label></div>`;
        display += '<div id="transparency-status" class="grpnote" role="status"></div>';
        html += group('layers-display', 'Display', display, 'aids');
        return html;
    }
    // The tree's controls wired to the view, once the tree is written.
    function wireHud() {
        const on = (id, type, handler) => { const element = document.getElementById(id); if (element)
            element.addEventListener(type, handler); };
        const toggleOf = (id, set) => on(id, 'change', e => { set(e.target.checked); updateLegend(); draw(); });
        on('vex', 'input', e => { vexag = parseFloat(e.target.value); draw(); });
        on('body-alpha', 'input', e => { bodyAlpha = parseFloat(e.target.value); draw(); });
        toggleOf('by-model', v => { colourByModel = v; recolourDeposits(); });
        toggleOf('label-all', v => { labelEverything = v; });
        toggleOf('body-blocks', v => { bodiesAsBlocks = v; });
        toggleOf('grd', v => { showGround = v; });
        toggleOf('flr', v => { showFloor = v; });
        toggleOf('dep', v => { showDepths = v; });
        toggleOf('motion', v => { cameraMotion = v; motionChosen = true; });
        toggleOf('hol', v => { showHoles = v; });
        toggleOf('hlab', v => { labelHistorical = v; });
        toggleOf('bnd', v => { showBoundary = v; });
        // A choice unticked (by the legend, a link or a restored view) leaves the grey relief.
        hud.querySelectorAll('input[name="ground-picture"]').forEach(radio => radio.addEventListener('change', () => {
            const k = radio.id === 'pic-none' ? -1 : +radio.id.slice(4);
            if (radio.checked)
                pictureChosen = k;
            else if (pictureChosen === k)
                pictureChosen = -1;
            hud.querySelectorAll('input[name="ground-picture"]').forEach(other => { other.checked = other.id === (pictureChosen < 0 ? 'pic-none' : `pic-${pictureChosen}`); });
            updateLegend();
            draw();
        }));
        hud.querySelectorAll('input[data-pic-grid]').forEach(tick => tick.addEventListener('change', () => {
            const k = +tick.dataset.picGrid;
            gridShown[k] = tick.checked;
            const slider = document.getElementById(`pic-alpha-${k}`);
            if (slider)
                slider.hidden = !tick.checked;
            updateLegend();
            draw();
        }));
        hud.querySelectorAll('input[data-pic-alpha]').forEach(input => input.addEventListener('input', () => { gridOpacity[+input.dataset.picAlpha] = parseFloat(input.value); updateLegend(); requestDraw(); }));
        hud.querySelectorAll('input[data-ov]').forEach(cb => cb.addEventListener('change', e => { const oi = +e.target.dataset.ov; overlayVisible[oi] = e.target.checked; if (overlayVisible[oi])
            ensureOverlay(oi);
        else
            releaseOverlay(oi); updateLegend(); draw(); }));
        hud.querySelectorAll('input[data-g]').forEach(cb => cb.addEventListener('change', e => { geoVisible[parseInt(e.target.dataset.g, 10)] = e.target.checked; updateLegend(); draw(); }));
        hud.querySelectorAll('input[data-tx]').forEach(cb => cb.addEventListener('change', e => { texturedVisible[e.target.dataset.tx] = e.target.checked; updateLegend(); draw(); }));
        hud.querySelectorAll('input[data-cloud]').forEach(cb => cb.addEventListener('change', () => { cloudShown[+cb.dataset.cloud] = cb.checked; inspector?.refresh(); draw(); }));
        hud.querySelectorAll('input[data-proposed]').forEach(cb => cb.addEventListener('change', e => { proposedAreaOn[e.target.dataset.proposed] = e.target.checked; rebuildHoles(); updateLegend(); draw(); }));
        hud.querySelectorAll('input[data-holes]').forEach(cb => cb.addEventListener('change', e => { holeAreaOn[e.target.dataset.holes] = e.target.checked; rebuildHoles(); updateLegend(); draw(); }));
        hud.querySelectorAll('input[data-i]').forEach(cb => cb.addEventListener('change', e => {
            const tick = e.target;
            visible[+tick.dataset.i] = tick.checked;
            updateLegend();
            draw();
        }));
        on('alp', 'input', e => { groundOpacity = parseFloat(e.target.value); draw(); });
        (S.overlays || []).forEach((_, oi) => overlayLoadStatus(oi));
        drillLogs.controls(document.getElementById('drill-log-controls'), () => { if (inspector)
            inspector.setIntervals(drillLogs.picks); updateLegend(); draw(); });
        // A licence with no holes, trenches, logs or drilling documents lists no Drilling group: the
        // group is built before the drill logs' controls fill their place in it, so it is taken out once
        // they have and it is still empty.
        const drillingGroup = document.getElementById('layers-drilling');
        if (drillingGroup && !drillingGroup.querySelector(':scope>:not(summary):not(#drill-log-controls), #drill-log-controls>*'))
            drillingGroup.remove();
        hud.querySelectorAll('button[data-row-action]').forEach(button => button.addEventListener('click', () => rowAction(button)));
        hud.querySelectorAll('input[data-layer-alpha]').forEach(input => input.addEventListener('input', () => { layerAlpha[+input.dataset.layerAlpha] = parseFloat(input.value); requestDraw(); }));
        SceneToolbar.relabel(hud);
        syncGroups();
        layerLoadStatus();
        fillRanges(hud);
        menuLists(hud);
    }
    // A layer's actions in its row of the tree, shown while the pointer is on the row or the keyboard
    // in it, as Blueprint's minimal icon buttons (the owner's decision of 4 December 2026): frame
    // the layer in the view; for a body or a geological surface isolate it (Isolate as its details
    // give it), show its details and, for a body, set its own opacity on a slider beneath the row,
    // which the opacity of bodies and shells multiplies. The actions are faded out rather than hidden while the row is not in use, since a hidden button
    // cannot take the keyboard's focus and Tab would pass them by; they stay while one is pressed
    // (a layer isolated, a slider open), and on a screen without a pointer that hovers. They lie
    // over the end of the row rather than beside it (the page's CSS), so a row's name keeps the
    // panel's width: deep in the tree, the Mongolian names especially, beside them it wrapped to
    // half a dozen lines.
    function rowActions(key) {
        const [kind, first] = key.split(':'), i = +first, body = kind === 'body';
        const buttons = [['frame', 'zoom-to-fit', 'Zoom to the layer', '']];
        if (body || kind === 'geology')
            buttons.push(['isolate', 'eye-open', 'Isolate', ` aria-pressed="${isolated && isolated.kind === (body ? 'body' : 'geology') && isolated.index === (body ? ownerOf(i) : i)}"`]);
        if (body)
            buttons.push(['opacity', 'tint', 'Opacity', ` aria-expanded="false" aria-controls="layer-alpha-${i}"`]);
        if (body || kind === 'geology')
            buttons.push(['details', 'info-sign', 'Show details', '']);
        const slider = body ? `<label class="layer-alpha" id="layer-alpha-${i}" hidden>${escapeHTML(say('Opacity'))} <input type="range" min="0.05" max="1" step="0.05" value="${layerAlpha[i] ?? 1}" data-layer-alpha="${i}"></label>` : '';
        return `<span class="row-actions">${buttons.map(([action, icon, tip, state]) => `<button type="button" class="icon" data-row-action="${action}" data-feature="${escapeHTML(key)}" data-tip="${tip}"${state}><scene-icon name="${icon}"></scene-icon></button>`).join('')}</span>${slider}`;
    }
    // Where a layer of the tree lies: a shell's or a surface's box, the extents of a group of
    // sections or trenches, or the rings of an outline layer.
    function layerPoints(key) {
        const [kind, ...rest] = key.split(':'), index = +rest[0];
        if (kind === 'geology') {
            const m = geoMeshes[index];
            if (!m || !decoding)
                return null;
            const b = m.bounds ??= SceneInspection.vertexBounds(surfaceVertices(S.geology[index]));
            return b ? [[b[0], b[1], b[2]], [b[3], b[4], b[5]]] : null;
        }
        if (kind === 'tx') {
            const points = (texturedToggles[rest.join(':')] || []).flatMap(k => featurePoints(`${isTrench(textured[k]) ? 'trench' : 'section'}:${textured[k].index}`) || []);
            return points.length ? points : null;
        }
        if (kind === 'ov') {
            const rings = overlayRings[index] || (Array.isArray(S.overlays[index].rings) ? S.overlays[index].rings : []);
            const points = rings.flatMap((_, r) => featurePoints(`overlay:${index}:${r}`) || []);
            return points.length ? points : null;
        }
        return featurePoints(key);
    }
    function rowAction(button) {
        const key = button.dataset.feature || '', [kind, first] = key.split(':'), i = +first;
        if (button.dataset.rowAction === 'frame') {
            let tries = 0;
            const frame = () => { const points = layerPoints(key); if (points && points.length)
                frameFeature(points);
            else if (tries++ < 100)
                setTimeout(frame, 50); };
            frame();
        }
        if (button.dataset.rowAction === 'isolate') {
            const target = { kind: kind === 'body' ? 'body' : 'geology', index: kind === 'body' ? ownerOf(i) : i };
            if (isolated && isolated.kind === target.kind && isolated.index === target.index)
                showAll();
            else
                isolate(target.kind, i);
        }
        if (button.dataset.rowAction === 'opacity') {
            const slider = document.getElementById(`layer-alpha-${i}`);
            if (slider) {
                slider.hidden = !slider.hidden;
                button.setAttribute('aria-expanded', String(!slider.hidden));
                if (!slider.hidden)
                    slider.querySelector('input')?.focus();
            }
        }
        if (button.dataset.rowAction === 'details' && inspector) {
            panels.show('details');
            inspector.inspect(key);
        }
    }
    // The filter at the head of the layer tree (the owner's decision of 4 December 2026): it keeps
    // the rows whose name holds what is typed, in English or in Mongolian, with the groups holding
    // them, which it opens, and every row of a group whose own name holds it; while it finds
    // nothing it says so, in the manner of Blueprint's non-ideal state. Cleared, it closes the
    // groups it opened, and the tree is as it was. It keeps what is typed through a change of
    // language, which rebuilds the tree.
    let layerFilter = '';
    let filterOpened = null;
    const FILTER_ROWS = '.layer-row,label.shell,.row,.proposed-hole,label.row';
    function filterBox() {
        const label = escapeHTML(say('Filter layers'));
        return `<div class="tree-filter" data-filter-keep><scene-icon name="search"></scene-icon><input id="layer-filter" type="search" autocomplete="off" spellcheck="false" placeholder="${label}" aria-label="${label}" aria-controls="hud" value="${escapeHTML(layerFilter)}"></div>`;
    }
    // Each heading and row of the tree carries its name in the other language (data-other), read
    // from the tree written in it, which holds the same rows in the same order.
    function nameInOtherLanguage(other) {
        const holder = document.createElement('template');
        holder.innerHTML = other;
        const named = `summary,${FILTER_ROWS}`, here = hud.querySelectorAll(named), there = holder.content.querySelectorAll(named);
        if (here.length !== there.length)
            return;
        here.forEach((element, k) => { element.dataset.other = there[k].textContent || ''; });
    }
    function wireFilter(focused) {
        const input = document.getElementById('layer-filter');
        input.addEventListener('input', () => { layerFilter = input.value; applyFilter(); });
        input.addEventListener('keydown', event => { if (event.key === 'Escape' && input.value) {
            input.value = '';
            layerFilter = '';
            applyFilter();
            event.stopPropagation();
        } });
        applyFilter();
        if (focused)
            input.focus();
    }
    function applyFilter() {
        const query = layerFilter.trim().toLocaleLowerCase(), empty = document.getElementById('layer-filter-empty');
        hud.querySelectorAll('.filtered-out').forEach(element => element.classList.remove('filtered-out'));
        if (!query) {
            if (filterOpened)
                for (const [id, open] of Object.entries(filterOpened)) {
                    const details = document.getElementById(id);
                    if (details instanceof HTMLDetailsElement)
                        details.open = open;
                }
            filterOpened = null;
            if (empty)
                empty.hidden = true;
            return;
        }
        if (!filterOpened) {
            const opened = {};
            hud.querySelectorAll('details.layer-group').forEach(details => { opened[details.id] = details.open; });
            filterOpened = opened;
        }
        const holds = (element) => !!element && `${element.textContent}\n${element.dataset.other || ''}`.toLocaleLowerCase().includes(query);
        let found = 0;
        // Whether anything in a group (or a wrapper of rows) is kept; a group whose name holds what is
        // typed keeps all it holds.
        const visit = (container, whole) => {
            let kept = false;
            for (const child of Array.from(container.children)) {
                if (child.tagName === 'SUMMARY' || child.hasAttribute('data-filter-keep'))
                    continue;
                let keep = whole;
                if (child instanceof HTMLDetailsElement && child.classList.contains('layer-group')) {
                    const named = !whole && holds(child.querySelector(':scope>summary'));
                    keep = visit(child, whole || named) || named || whole;
                    if (named)
                        found++;
                    if (keep && !whole)
                        child.open = true;
                }
                else if (child.matches(FILTER_ROWS)) {
                    if (!whole && holds(child)) {
                        keep = true;
                        found++;
                    }
                }
                else if (child.querySelector(`${FILTER_ROWS},details.layer-group`))
                    keep = visit(child, whole) || whole;
                child.classList.toggle('filtered-out', !keep);
                kept ||= keep;
            }
            return kept;
        };
        visit(hud, false);
        if (empty)
            empty.hidden = found > 0;
    }
    // What a proposed hole's colour and drawing mean, and the classes of the holes shown with their
    // counts, in words. Each hole is drawn in its drill package's colour, by its place in its
    // calculation's programme (color_ramps.proposed_hole_colour), so the legend gives a row for each
    // colour shown, naming the places it stands for, a design option's last; a hole whose page
    // records no package colour is drawn in the one planned colour, its row as before.
    function proposedLegend() {
        if (!showHoles)
            return '';
        const shownHoles = holes.filter((o, i) => o.kind === 'proposed' && o.path && holeAreaShown(i));
        if (!shownHoles.length)
            return '';
        const counts = new Map();
        shownHoles.forEach(o => { const key = SceneInspection.proposedClass(o.h.proposal); counts.set(key, (counts.get(key) || 0) + 1); });
        const colours = new Map();
        shownHoles.forEach(o => {
            const p = o.h.proposal, key = p?.package_colour || '', row = colours.get(key) || { p, places: new Set() };
            if (key && SceneInspection.finite(p?.programme_rank))
                row.places.add(p.programme_rank);
            colours.set(key, row);
        });
        const first = ([key, row]) => !key ? -1 : row.places.size ? Math.min(...row.places) : Infinity;
        const rows = [...colours.entries()].sort((a, b) => first(a) - first(b)).map(([key, row]) => `<div>${proposedSwatch(row.p)}${escapeHTML(!key ? say('Proposed drill hole: planned, not drilled') : row.places.size ? format('Programme hole {0}', [...row.places].sort((a, b) => a - b).join(', ')) : say('Pareto-optimal option'))}</div>`).join('');
        const coloured = [...colours.keys()].some(Boolean);
        return `<div class="entry"><b>${escapeHTML(say('Proposed drill holes'))}</b>${coloured ? `<div><small>${escapeHTML(say("Planned, not drilled, each in the colour its drill package draws it in, by its place in its drill calculation's programme:"))}</small></div>` : ''}${rows}${Object.keys(SceneInspection.PROPOSED_CLASSES).filter(k => counts.has(k)).map(k => `<div><small>${escapeHTML(say(SceneInspection.PROPOSED_CLASSES[k]))} (${counts.get(k)})</small></div>`).join('')}${tierLegend(shownHoles)}<div><small>${escapeHTML(say("Line: the planned path. Sleeve: the predicted target interval, or a deposit-body hole's stretch through its body. Wider: the best-ranked hole of each drill calculation."))}</small></div></div>`;
    }
    // The tiers of the proposed holes shown other than target holes, each by the code its ids carry.
    function tierLegend(shown) {
        const tiers = new Set(shown.map(o => o.h.proposal?.tier || 'target'));
        return Object.keys(SceneInspection.TIER_KEYS).filter(t => tiers.has(t)).map(t => `<div><small>${escapeHTML(say(SceneInspection.TIER_KEYS[t]))}</small></div>`).join('');
    }
    // The picture laid on the ground as the tree and the legend name it, and the date of its scene
    // (the scene's id where no date is recorded), which stays as recorded.
    const PICTURE_TITLE = 'Satellite image (Sentinel-2 natural colour)';
    function pictureTitle(record) { return isPhoto(record) ? say(PICTURE_TITLE) : say(record.name); }
    function pictureDate(record) { return record.selection?.acquired || record.selection?.scene || ''; }
    // Its legend. The satellite picture's: its name, the run it is of, how it is drawn from the
    // reflectance, that it is a picture of the ground and not data, and the attribution its data
    // licence asks for. A magnetic grid's: its quantity, survey and colour bar on the magnetics
    // package's scale, the run's note on where and how the grid was predicted, its run and file.
    function pictureLegend(p) {
        const row = (text) => `<div><small>${escapeHTML(text)}</small></div>`;
        if (!isPhoto(p))
            return `<div class="entry"><b>${escapeHTML(pictureTitle(p))}</b>${p.survey ? `<div>${escapeHTML(say(p.survey))}</div>` : ''}${stretchHTML(p.legend ? [p.legend] : [])}${(p.notes || []).map(text => row(say(text))).join('')}${p.run_id ? row(format('Run {0}', p.run_id)) : ''}${p.grid ? row(p.grid) : ''}</div>`;
        return `<div class="entry"><b>${escapeHTML(say(PICTURE_TITLE))}</b><div>${escapeHTML(say(p.name))}</div>${p.run_id ? row(format('Run {0}', p.run_id)) : ''}${p.legend?.note ? row(say(p.legend.note)) : ''}${p.attribution ? row(say(p.attribution)) : ''}</div>`;
    }
    // What the sleeves in the bodies' colours on the holes mean, while any is shown, with a swatch
    // of each colour shown.
    function crossingLegend() {
        const colours = [...new Set(crossings.filter(crossingShown).map(x => `rgb(${meshes[x.body].colour.map(v => Math.round(v * 255)).join(',')})`))];
        if (!colours.length)
            return '';
        return `<div class="entry"><div>${colours.map(c => `<span class="sw" style="background:${c}"></span>`).join('')}${escapeHTML(say("Hole interval inside a deposit body, in the body's colour"))}</div></div>`;
    }
    // The legend (SceneLegend): an entry for what each layer shown draws, in the layer tree's order
    // (proposed holes, deposit bodies, drilling, the magnetic, IP and coincidence models with their
    // sections, geology, geochemistry, the picture on the ground, the sub-areas) and words. A press on an entry hides its layers
    // through the tree's ticks and keeps the entry, dimmed, to show them again.
    const LEGEND_PLACE = { proposed: 0, targeting: 0, deposits: 1, drilling: 2, magnetics: 3, ip: 4, coincidence: 5, certainty: 6, geology: 7, geochemistry: 8, other: 8, ground: 9, context: 10 };
    let legend = null;
    const legendOrder = (category, rank) => (LEGEND_PLACE[category] ?? LEGEND_PLACE.other) * 1e7 + rank;
    // The legend lists what is on the screen (the owner's decision of 4 December 2026): a shell, a
    // deposit body, a section or a trench switched on whose box lies wholly outside the view is left
    // out of it while it does (a group of sections or trenches while all of them do), and a note at the legend's foot says how many are. A box is outside the view
    // when all eight of its corners lie beyond one and the same side of it (the camera's clip
    // space), so a box the camera is inside, or one that crosses the view's edge, is on the
    // screen; one whose geometry has not yet loaded counts as on it. The camera's moves rebuild
    // the legend only once they settle with another set of layers in view (followLegendView), so a
    // turn of the view does not rebuild it on every frame.
    function boxOnScreen(points) {
        if (!currentMvp || !points || !points.length)
            return true;
        const lo = [0, 1, 2].map(k => Math.min(...points.map(p => p[k]))), hi = [0, 1, 2].map(k => Math.max(...points.map(p => p[k]))), beyond = [0, 0, 0, 0, 0, 0];
        for (const e of [lo[0], hi[0]])
            for (const n of [lo[1], hi[1]])
                for (const z of [lo[2], hi[2]]) {
                    const c = mulVec(currentMvp, [...displayed(e, n, z), 1]);
                    for (let axis = 0; axis < 3; axis++) {
                        if (c[axis] < -c[3])
                            beyond[2 * axis]++;
                        if (c[axis] > c[3])
                            beyond[2 * axis + 1]++;
                    }
                }
        return !beyond.some(corners => corners === 8);
    }
    const inView = (key) => boxOnScreen(featurePoints(key));
    const texturedKey = (m) => `${isTrench(m) ? 'trench' : 'section'}:${m.index}`;
    function legendViewKey() {
        return [...meshes.map((_, i) => visible[i] && !inView(`body:${i}`) ? i : -1).filter(i => i >= 0), '|',
            ...textured.map((m, k) => texturedVisible[m.toggle] && !inView(texturedKey(m)) ? k : -1).filter(k => k >= 0)].join(',');
    }
    let legendView = '', legendViewTimer = 0;
    function followLegendView() {
        if (!legend || legendViewKey() === legendView)
            return;
        clearTimeout(legendViewTimer);
        legendViewTimer = setTimeout(() => { if (legendViewKey() !== legendView)
            updateLegend(); }, 300);
    }
    // The key of the marks (the owner's request of 10 December 2026, after the diagonal stripes of
    // the magnetisation amplitude shells were taken for a fault of the drawing): what each way the
    // view marks a thing says, a row a mark, each with the swatch the legend draws that mark with,
    // shown only while a layer on the screen draws the mark. It heads the legend and switches
    // nothing. What a mark means is said here alone: the entries below keep their names and values.
    // A line whose own entry shows and names it (a drilled or proposed hole, a trench, a sub-area's
    // dashed outline) has no row here.
    function marksEntry() {
        const shown = meshes.map((_, i) => i).filter(i => visible[i] && !ghostBody(i) && inView(`body:${i}`)), first = (test) => shown.find(test);
        const plain = first(i => !meshes[i].stripes && certaintyOf[i] < 0 && !isCoincidence(i)), striped = first(i => !!meshes[i].stripes);
        const faintCells = (i) => !!(S.bodies[i].cell_mask?.beyond || S.bodies[i].surface?.beyond);
        // The faint swatch is a plain body's where one is shown, so it shows faintness alone.
        const beyond = first(i => faintCells(i) && !meshes[i].stripes) ?? first(faintCells), certain = first(i => certaintyOf[i] >= 0), coincidence = first(isCoincidence);
        const deposits = shown.filter(isDeposit), glowing = deposits.some(i => glowOf(i) > 0);
        // The hung IP sections shown and the 3-D model a slice is drawn of. A section carries its
        // depth of investigation and its chargeable contour as lines, as the IP package draws them
        // (doi_paths, threshold_paths); on a page written from 10 to 13 December 2026 it records
        // instead whether its image holds faint cells beyond the depth of investigation and a stepped
        // line along them, and on one written before it records neither and its note says both.
        const hung = textured.filter(m => !isTrench(m) && texturedVisible[m.toggle] && inView(texturedKey(m))).map(m => m.index);
        const model = MODELS.find(m => m.key === sections?.drawn()) ?? MODELS.find(m => m.key === volumes?.drawn());
        const middle = (colours) => { const kept = (colours || []).filter(c => /^#[0-9a-f]{6}$/i.test(c)); return kept[Math.floor(kept.length / 2)] || ''; };
        const faintSection = hung.find(i => S.textured[i].beyond_doi), faint = beyond !== undefined ? swatchBackground(rgb(meshes[beyond].colour), !!meshes[beyond].stripes)
            : faintSection !== undefined ? middle(texturedLegend(faintSection).colours) : model ? middle(SHELL_SCALES[model.scale]?.colours) : '';
        const doiLine = hung.some(i => S.textured[i].doi_line) || !!sections?.drawn();
        const sectionDoi = hung.some(i => !!S.textured[i].doi_paths?.length), sectionContour = hung.some(i => !!S.textured[i].threshold_paths?.length);
        const ipLine = (S.overlays || []).find((ov, oi) => { if (!overlayVisible[oi] || ov.label_role !== 'line')
            return false; const rings = Array.isArray(ov.rings) ? ov.rings : overlayRings[oi]; return !rings || rings.some(r => !!r.stations); });
        const sw = (background, opacity = 1) => `<span class="sw" style="background:${background}${opacity < 1 ? `;opacity:${opacity}` : ''}"></span>`;
        const row = (symbol, words, tip = '') => `<div${tip ? ` title="${escapeHTML(tip)}"` : ''}>${symbol}<span>${escapeHTML(words)}</span></div>`;
        const rows = [];
        if (plain !== undefined)
            rows.push(row(sw(swatchBackground(rgb(meshes[plain].colour), false)), say('Plain fill: a model shell or a deposit-hypothesis body'), say("A shell of susceptibility, chargeability, resistivity or conductivity, or a deposit-hypothesis body. A shell's colour says what was measured and its level on the quantity's fixed scale, which the colour bars below give; a deposit-hypothesis body's colour is named in its entry.")));
        // The amplitude shells shown name the stage of the inversion that made each (MAG-08).
        const stages = [...new Set(shown.filter(i => !!meshes[i].stripes).map(i => SceneInspection.mviStage(S.bodies[i])))].join(', ');
        if (striped !== undefined)
            rows.push(row(sw(swatchBackground(rgb(meshes[striped].colour), true)), format('Diagonal stripes: magnetisation amplitude (MVI, {0})', stages), say('A magnetisation amplitude (MVI) shell, its certain core and widest extent. They share the susceptibility colour scale, so the stripes tell the two apart.')));
        if (faint)
            rows.push(row(sw(faint, FAINT_BEYOND), say('Faint: cells beyond the depth of investigation'), format('Faint, at {0} %: cells beyond the depth of investigation, which the readings constrain too weakly to draw as a body', Math.round(100 * FAINT_BEYOND))));
        if (certain !== undefined)
            rows.push(row(sw(swatchBackground(rgb(meshes[certain].colour), !!meshes[certain].stripes), FAINT_ENSEMBLE), say("See-through: a shell's certain core or widest extent"), say("Drawn see-through in its shell's colour, over the shell.")));
        if (glowing)
            rows.push(row(['very strong', 'strong', 'positive'].map(glowSwatch).join(''), say("White glow, in three strengths: a deposit-hypothesis body's evidence"), say("The white glow is the band of the leading deposit model's weighted support ratio against barren ground (Kass and Raftery's 1995 categories for a Bayes factor, a convention here), whatever the colour.")));
        // A deposit body is labelled, its dot before its name, while Label every anomaly body is on or it glows.
        const labelled = deposits.find(i => labelEverything || !tooWeak(i));
        if (labelled !== undefined)
            rows.push(row(`<span class="sw dot" style="background:${css(modelColour(labelled) ?? meshes[labelled].colour)}"></span>`, say("Coloured dot on a label: the body's leading deposit model"), say("In its leading deposit model's colour, whatever the body is filled in.")));
        if (coincidence !== undefined)
            rows.push(row(sw(css(meshes[coincidence].colour)), say('Sky blue: ground both magnetic and chargeable'), say('A coincidence volume: the cells a magnetic body and a chargeable body both hold.')));
        // How the bodies shown are drawn, which Show bodies as blocks switches; a body its page gives no
        // surface (one written before 10 December 2026) is drawn as its cells whatever the switch.
        const surface = shown.some(i => !bodiesAsBlocks && !!S.bodies[i].surface), cells = shown.some(i => bodiesAsBlocks || !S.bodies[i].surface);
        if (surface)
            rows.push(row(iconSwatch('surface'), say('Bodies drawn as the surface between the cell centres'), say("Show bodies as blocks (raw, true cells), under Display, draws them as their model's cells instead.")));
        if (cells)
            rows.push(row(iconSwatch('volume'), say("Bodies drawn as their model's raw cells"), bodiesAsBlocks ? say('Show bodies as blocks (raw, true cells), under Display, is on.') : ''));
        if (showBoundary && !localHole && (S.boundary || []).length)
            rows.push(row(lineSwatch(sceneStyle.boundary, 'solid'), say('Solid black line: the licence boundary')));
        if (ipLine)
            rows.push(row(lineSwatch(ipLine.classes[0]?.colour ?? sceneStyle.outline_fallback, 'ticked'), say('Ticks and an arrow on an IP line: its stations and the way its chainage runs')));
        if (doiLine)
            rows.push(row(lineSwatch(sceneStyle.doi_line ?? sceneStyle.boundary, 'stepped'), say('Black stepped line on a section: the depth of investigation'), say('It steps along the boundary between the cells inside the judged depth of investigation and the faint cells beyond it.')));
        if (sectionDoi)
            rows.push(row(lineSwatch(sceneStyle.doi_line ?? sceneStyle.boundary, 'solid'), say('Thin black line on an IP section: the depth of investigation'), say("As the IP package draws it, over a light edge; the section's entry says how it is found.")));
        if (sectionContour)
            rows.push(row(lineSwatch(sceneStyle.doi_line ?? sceneStyle.boundary, 'dashed'), say("Dashed black line on an IP section: its run's chargeable threshold"), say("As the IP package draws it, only where the chargeability above the depth of investigation reaches the threshold.")));
        return rows.length ? { key: 'marks', order: -1, html: `<div class="entry" id="legend-marks"><b>${escapeHTML(say('What the marks mean'))}</b>${rows.join('')}</div>` } : null;
    }
    // The legend follows every change of what is shown, and the tree's group ticks and counts with it.
    function updateLegend() {
        if (!switchingArea)
            syncGroups();
        const body = document.getElementById('legend-body');
        if (!body)
            return;
        let prefix = '';
        if (!document.getElementById('legend-layers'))
            body.innerHTML = '<div id="legend-actions" hidden></div><div class="note" id="legend-hint"></div><div id="legend-layers"></div><div id="legend-empty" class="note"></div>';
        const host = document.getElementById('legend-layers');
        if (!legend)
            legend = SceneLegend.install({ host, actions: document.getElementById('legend-actions'), tick: selector => hud.querySelector(selector),
                batch: change => { switchingArea = true; try {
                    change();
                }
                finally {
                    switchingArea = false;
                } draw(); }, refresh: updateLegend, say, format });
        legend.prune();
        const hidden = new Set(legend.hidden), held = (key, selector) => !!legend.remembered(key)?.includes(selector);
        const entries = [], title = (words) => `<div class="entry"><b>${escapeHTML(words)}</b></div>`;
        const marks = marksEntry();
        if (marks)
            entries.push(marks);
        // The proposed holes shown, all of them switched by their areas' ticks.
        const proposedTicks = Object.keys(proposedAreaOn).map(area => `input[data-proposed="${CSS.escape(area)}"]`);
        const proposed = proposedLegend();
        if (proposed || hidden.has('proposed-holes'))
            entries.push({ key: 'proposed-holes', order: legendOrder('proposed', 0), html: proposed || title(say('Proposed drill holes')), ticks: proposedTicks });
        // The drilled holes, their logs and the stretches of them inside the deposit bodies.
        const crossing = crossingLegend();
        if (crossing)
            entries.push({ key: 'crossings', order: legendOrder('drilling', 0), html: crossing });
        const holeTicks = AREAS.length ? Object.keys(holeAreaOn).map(area => `input[data-holes="${CSS.escape(area)}"]`) : ['#hol'], logs = drillLogs.legendHTML(showHoles && tracedHoles);
        if (logs || hidden.has('holes'))
            entries.push({ key: 'holes', order: legendOrder('drilling', 1), html: logs || title(say('Drill holes')), ticks: holeTicks });
        // A ghost is not drawn in its swatch's colour, so its entry is dimmed as it is.
        // The shells on a fixed scale (color_ramps.SHELL_SCALES) share one entry a scale: the scale's
        // bar, with a tick over it at each level shown and a marker at the level of the shell whose
        // details are open, and a row for each shell. A shell on no scale has an entry of its own.
        const openShell = (() => { const match = /^(?:body|piece):(\d+)/.exec(openFeature() || ''); return match ? +match[1] : -1; })();
        const scaled = new Map();
        let offScreen = 0;
        const away = (i) => { if (visible[i] && !inView(`body:${i}`)) {
            offScreen++;
            return true;
        } return false; };
        meshes.forEach((_, i) => {
            const scale = S.bodies[i].scale;
            if (!scale || !SHELL_SCALES[scale] || certaintyOf[i] >= 0 || isCoincidence(i) || isDeposit(i) || away(i))
                return;
            if (visible[i] || held(`scale:${scale}`, `input[data-i="${i}"]`)) {
                if (!scaled.has(scale))
                    scaled.set(scale, []);
                scaled.get(scale).push(i);
            }
        });
        const barsDrawn = new Set();
        scaled.forEach((members, name) => {
            const shown = members.filter(i => visible[i]), first = members[0], key = `scale:${name}`;
            if (shown.length)
                barsDrawn.add(name);
            const rows = shown.map(i => { const bd = S.bodies[i]; return `<div class="${ghostBody(i) ? 'ghost' : ''}"><span class="sw" style="background:${swatchBackground(rgb(meshes[i].colour), !!meshes[i].stripes)}"></span>${escapeHTML(shellName(bd))}${scopeWhere(bd) ? ` <small>${escapeHTML(scopeWhere(bd))}</small>` : ''}</div>`; }).join('');
            entries.push({ key, order: legendOrder(categoryOf(S.bodies[first], 'body'), 1000 + first), ticks: members.map(i => `input[data-i="${i}"]`),
                html: `<div class="entry"><b>${escapeHTML(SceneInspection.quantity(name))}${shown.length ? ` (${shown.length})` : ''}</b>${shown.length ? scaleBar(name, shown, shown.includes(openShell) || certaintyOf[openShell] >= 0 ? openShell : -1) + rows : ''}</div>` });
        });
        meshes.forEach((m, i) => {
            const key = `body:${i}`;
            if (!(visible[i] || hidden.has(key)) || certaintyOf[i] >= 0 || isCoincidence(i) || isDeposit(i))
                return;
            const bd = S.bodies[i];
            if (bd.scale && SHELL_SCALES[bd.scale] || away(i))
                return;
            entries.push({ key, order: legendOrder(categoryOf(bd, 'body'), 1000 + i), ticks: [`input[data-i="${i}"]`],
                html: `<div class="entry${ghostBody(i) ? ' ghost' : ''}"><span class="sw" style="background:${swatchBackground(rgb(m.colour), !!meshes[i].stripes)}"></span>${escapeHTML(shellName(bd))}${scopeWhere(bd) ? ` <small>${escapeHTML(scopeWhere(bd))}</small>` : ''}</div>` });
        });
        // The coincidence volumes share one entry.
        const coincident = meshes.map((m, i) => ({ m, i })).filter(({ i }) => isCoincidence(i) && !(visible[i] && away(i)) && (visible[i] || held('coincidence', `input[data-i="${i}"]`)));
        if (coincident.length)
            entries.push({ key: 'coincidence', order: legendOrder('coincidence', 0), ticks: coincident.map(({ i }) => `input[data-i="${i}"]`),
                html: `<div class="entry"><span class="sw" style="background:${css(coincident[0].m.colour)}"></span>${escapeHTML(say('Magnetic and chargeable coincidence'))} (${coincident.length})</div>` });
        // The deposit bodies shown share one entry in four groups: what was measured, a row for each
        // quantity's fill among them while they are filled by quantity; the deposit type, a row for
        // each leading deposit model among them, a dot in its colour as on the labels (a square while
        // the reader fills the bodies by deposit model); the evidence, a row for each band of white
        // glow; and how many of them their run ranks barren ground first. Each body is named by its
        // label above it.
        const deposits = meshes.map((m, i) => ({ m, i })).filter(({ i }) => visible[i] && isDeposit(i) && !away(i));
        if (deposits.length) {
            const models = new Map(), fills = new Map(), bands = new Map();
            let barren = 0, barrenGlowing = 0;
            deposits.forEach(({ m, i }) => {
                const deposit = S.bodies[i].deposit, key = deposit.leading?.model || '', row = models.get(key) || { colour: modelColour(i) ?? m.colour, label: deposit.leading?.label || 'no deposit model ranked', count: 0 };
                row.count++;
                models.set(key, row);
                if (deposit.fill && !colourByModel) {
                    const fill = fills.get(deposit.fill) || { colour: m.colour, count: 0 };
                    fill.count++;
                    fills.set(deposit.fill, fill);
                }
                const band = glowOf(i) > 0 ? deposit.glow ?? deposit.evidence ?? '' : 'none';
                bands.set(band, (bands.get(band) || 0) + 1);
                if (SceneInspection.barrenFirst(deposit)) {
                    barren++;
                    if (glowOf(i) > 0)
                        barrenGlowing++;
                }
            });
            const dotted = fills.size > 0;
            entries.push({ key: 'deposits', order: legendOrder('deposits', 0), ticks: deposits.map(({ i }) => `input[data-i="${i}"]`), html: `<div class="entry"><b>${escapeHTML(say('Deposit-hypothesis bodies'))} (${deposits.length})</b>`
                    + (dotted ? `<div class="grp">${escapeHTML(say('Measured quantity (fill)'))}</div>`
                        + Object.keys(FILL_NAMES).filter(fill => fills.has(fill)).map(fill => `<div><span class="sw" style="background:${css(fills.get(fill).colour)}"></span>${escapeHTML(say(FILL_NAMES[fill]))} (${fills.get(fill).count})</div>`).join('') : '')
                    + `<div class="grp">${escapeHTML(say(dotted ? 'Deposit type (dot on the label)' : 'Deposit type (colour)'))}</div>`
                    + [...models.values()].map(row => `<div><span class="sw${dotted ? ' dot' : ''}" style="background:${css(row.colour)}"></span>${escapeHTML(say(row.label))} (${row.count})</div>`).join('')
                    + `<div class="grp">${escapeHTML(say('Evidence (white glow)'))}</div>`
                    + ['very strong', 'strong', 'positive', 'none'].filter(band => bands.has(band)).map(band => `<div>${glowSwatch(band)}${escapeHTML(band === 'none' ? SceneGlossary.bands(EVIDENCE_NONE) : SceneInspection.evidenceWords(band))} (${bands.get(band)})</div>`).join('')
                    + (barren ? `<div class="grp">${escapeHTML(say('Barren ground ranked first'))}</div><div>${escapeHTML(format('Barren ground ranked first, drawn as the rest: {0}, {1} of them glowing', barren, barrenGlowing))}</div>` : '')
                    + `<div><small>${escapeHTML(say("Each labelled with its rank in its area, its leading deposit model, and that model's weighted support ratio against barren ground (SR) with its band of evidence, and with its name too where bodies of equal evidence share a rank and model; the models' weights, and whether the run ranks barren ground first, are in each body's details. Every body is labelled, whatever its support ratio; with Label every anomaly body, under Display, off, one too weak to glow is labelled only while the pointer is over it or its details are open. Drawn solid whether they glow or not; the shells of their inversions open hidden, a tick away."))}</small></div>`
                    + (dotted ? `<div><small>${escapeHTML(say("Filled in the colour of the quantity each was found in, one colour for each quantity and not by value. Colour bodies by deposit model, under Display, fills them in their models' colours instead."))}</small></div>` : '') + '</div>' });
        }
        else if (hidden.has('deposits'))
            entries.push({ key: 'deposits', order: legendOrder('deposits', 0), ticks: [], html: title(say('Deposit-hypothesis bodies')) });
        // The certain cores and widest extents shown share one entry, a row each.
        const certain = meshes.map((_, i) => i).filter(i => certaintyOf[i] >= 0 && visible[i] && !away(i));
        if (certain.length)
            entries.push({ key: 'certainty', order: legendOrder('certainty', 0), ticks: certain.map(i => `input[data-i="${i}"]`),
                html: `<div class="entry"><b>${escapeHTML(say('How certain each body is'))}</b>${certain.map(i => `<div><span class="sw" style="background:${swatchBackground(rgb(meshes[i].colour), !!meshes[i].stripes)};opacity:${FAINT_ENSEMBLE}"></span>${escapeHTML(shellName(S.bodies[certaintyOf[i]]))} · ${escapeHTML(say(CERTAINTY_ROWS[S.bodies[i].certainty || ''] ?? S.bodies[i].name))}</div>`).join('')}</div>` });
        // A group the tree lists under several areas, and an outline layer listed once per area under
        // one name, keep one legend entry each, over the members shown.
        const toggleTick = (m) => `input[data-tx="${CSS.escape(m.toggle)}"]`;
        Object.keys(texturedGroups).forEach(g => {
            const key = `group:${g}`, members = texturedGroups[g].filter(i => !isProposedTrench(textured[i])), shown = members.filter(i => texturedVisible[textured[i].toggle] && (inView(texturedKey(textured[i])) || (offScreen++, false)));
            const kept = hidden.has(key) ? members.filter(i => held(key, toggleTick(textured[i]))) : [];
            if (!shown.length && !kept.length)
                return;
            const first = textured[(shown.length ? shown : kept)[0]];
            entries.push({ key, order: legendOrder(isTrench(first) ? 'drilling' : categoryOf(S.textured[first.index], 'textured'), 200000 + first.index), ticks: [...new Set((shown.length ? shown : kept).map(i => toggleTick(textured[i])))],
                html: shown.length ? `<div class="entry"><b>${escapeHTML(say(g))}</b>${legendHTML(shown, barsDrawn)}</div>` : title(say(g)) });
            // Under the first group of sections shown that has each line's own stretch besides, the switch
            // between that stretch and the shells' fixed scale.
            if (shown.some(i => S.textured[i].stretch_image) && !entries.some(entry => entry.key === 'section-stretch'))
                entries.push({ key: 'section-stretch', order: legendOrder(categoryOf(S.textured[first.index], 'textured'), 200000 + first.index) + 0.5,
                    html: stretchSwitch() });
        });
        // Each 3-D model a section or a volume is drawn of: its own stretch's bar, or its shells' scale's,
        // and the switch between them.
        modelsDrawn().forEach(key => {
            const model = MODELS.find(m => m.key === key);
            if (!model)
                return;
            const shell = S.bodies.find(bd => bd.scope === model.scope && String(bd.quantity || '').toLowerCase() === model.quantity), order = legendOrder(shell ? categoryOf(shell, 'body') : 'other', 150000);
            const bar = sectionStretch && model.stretch ? stretchHTML([model.stretch]) : barsDrawn.has(model.scale) ? `<div><small>${escapeHTML(say('On the same scale as the shells above.'))}</small></div>` : scaleBar(model.scale, [], -1);
            entries.push({ key: `model:${key}`, order, html: `<div class="entry" data-model="${escapeHTML(key)}"><b>${escapeHTML(SceneModelCells.title(model, S.bodies))}</b>${bar}</div>` });
            if (model.stretch && !entries.some(entry => entry.key === 'section-stretch'))
                entries.push({ key: 'section-stretch', order: order + 0.5, html: stretchSwitch() });
        });
        // The proposed trenches shown share one entry: one colour, planned and not dug.
        const planned = textured.filter(m => isProposedTrench(m) && (texturedVisible[m.toggle] || held('proposed-trenches', toggleTick(m))));
        if (planned.length) {
            const shownPlanned = planned.filter(m => texturedVisible[m.toggle]), c = S.textured[planned[0].index].trench.outline_rgb || [0.19, 0.16, 1];
            entries.push({ key: 'proposed-trenches', order: legendOrder('drilling', 300000), ticks: [...new Set(planned.map(toggleTick))],
                html: `<div class="entry"><b>${escapeHTML(say('Proposed trenches'))} (${shownPlanned.length || planned.length})</b><div><span class="sw" style="background:${css(c)}"></span>${escapeHTML(say('Proposed trench: planned, not dug'))}</div><div><small>${escapeHTML(say("Cut into the ground at the design's depth and width, its walls upright for their lowest 1.52 m, pits as square pits, nothing where nothing is dug; far off a line along what is dug, ticked at each bench and squared at each pit. Labelled with its id."))}</small></div></div>` });
        }
        // The picture laid on the ground: what it is, of which date and run, and that it is no data.
        const kept = pictureChosen >= 0 ? pictureChosen : PICTURES.findIndex((record, k) => isPhoto(record) && held('picture', `#pic-${k}`));
        if (kept >= 0 && (pictureChosen >= 0 || hidden.has('picture')))
            entries.push({ key: 'picture', order: legendOrder('ground', 0), ticks: [`#pic-${kept}`], html: pictureChosen >= 0 ? pictureLegend(PICTURES[kept]) : title(pictureTitle(PICTURES[kept])) });
        // Each magnetic grid shown over it: its quantity, survey and scale, and while it lies at less
        // than full opacity, that its colours are mixed with the ground's beneath.
        PICTURES.forEach((record, k) => {
            if (isPhoto(record))
                return;
            const key = `picture:${k}`;
            if (!gridShown[k] && !hidden.has(key))
                return;
            const mixed = gridShown[k] && gridOpacity[k] < 1 ? `<div><small>${escapeHTML(format(GRID_MIXED, Math.round(gridOpacity[k] * 100)))}</small></div>` : '';
            entries.push({ key, order: legendOrder('ground', 1 + k), ticks: [`#pic-${k}`], html: gridShown[k] ? pictureLegend(record).replace(/<\/div>$/, `${mixed}</div>`) : title(pictureTitle(record)) });
        });
        // A dashed outline's swatch is a row of its dashes (lineSwatch).
        const outlines = new Map();
        (S.overlays || []).forEach((ov, oi) => {
            const name = ov.name || ov.title || '', key = `outline:${name}`, tick = `input[data-ov="${oi}"]`;
            if (!overlayVisible[oi] && !held(key, tick))
                return;
            const entry = outlines.get(name) || { classes: [], dashed: ov.line_style === 'dashed', ticks: [], category: categoryOf(ov, 'overlay'), first: oi };
            outlines.set(name, entry);
            entry.ticks.push(tick);
            ov.classes.forEach(c => { const kept = entry.classes.find(k => k.key === c.key); if (kept)
                kept.count += c.count;
            else
                entry.classes.push({ ...c }); });
        });
        outlines.forEach(({ classes, dashed, ticks, category, first }, name) => {
            entries.push({ key: `outline:${name}`, order: legendOrder(category, 400000 + first), ticks,
                html: `<div class="entry"><b>${escapeHTML(say(name))}</b>${classes.slice(0, 8).map(c => `<div>${dashed ? lineSwatch(c.colour, 'dashed') : `<span class="sw" style="background:${css(c.colour)}"></span>`}${escapeHTML(say(c.label))} (${escapeHTML(c.count)})</div>`).join('')}</div>` });
        });
        if (isolated)
            prefix = `<div class="entry"><b>${escapeHTML(format('Isolated: {0}', isolatedName()))}</b><div><small>${escapeHTML(say('The other shells and surfaces are drawn as faint ghosts and cannot be picked.'))}</small></div></div>`;
        legend.render(prefix, entries);
        SceneGlossary.mark(host);
        document.getElementById('section-stretch')?.addEventListener('change', event => setSectionStretch(event.target.checked));
        document.getElementById('legend-hint').textContent = entries.some(entry => entry.ticks?.length) ? say('A press on an entry hides its layers; another shows them again.') : '';
        // The legend is a panel of the action bar, offered whatever is shown; with nothing shown that
        // has a colour to explain it says so rather than open empty.
        const empty = document.getElementById('legend-empty');
        empty.hidden = !!entries.length || !!prefix || !!offScreen;
        empty.textContent = say('No layer shown has a legend.');
        const outside = document.getElementById('legend-away') || document.createElement('div');
        outside.id = 'legend-away';
        outside.className = 'note';
        body.append(outside);
        outside.hidden = !offScreen;
        outside.textContent = offScreen === 1 ? say('One layer shown lies outside the view and is not listed.') : format('{0} layers shown lie outside the view and are not listed.', offScreen);
        legendView = legendViewKey();
    }
    // The toolbar: where to go, which way to look, the tools and the language.
    const openingArea = (() => { let best = -1, size = Infinity; (S.focus_areas || []).forEach((a, i) => { const [w, s, e, n] = a.bounds; if (O[0] >= w && O[0] <= e && O[1] >= s && O[1] <= n && (e - w) * (n - s) < size) {
        best = i;
        size = (e - w) * (n - s);
    } }); return best; })();
    const VIEWS = { plan: [0, 0], n: [0, 1.5707], s: [Math.PI, 1.5707], e: [Math.PI / 2, 1.5707], w: [-Math.PI / 2, 1.5707], oblique: [0.6, 0.9] };
    let inspecting = false;
    const toolbar = document.getElementById('toolbar'), actionBar = document.getElementById('action-bar'), dock = document.getElementById('dock');
    const tooltip = document.getElementById('tooltip');
    SceneToolbar.install(toolbar, tooltip);
    SceneToolbar.install(actionBar, tooltip, 'right');
    SceneToolbar.install(dock.querySelector('.dock-header'), tooltip);
    // The legend's terms give their meanings in the tooltip (SceneGlossary.mark); the Glossary panel
    // opens beside About.
    SceneToolbar.install(document.getElementById('legend-body'), tooltip);
    SceneGlossary.install(document.getElementById('glossary'), document.getElementById('glossary-open'));
    function buildToolbar() {
        document.getElementById('toolbar-title').textContent = say(S.project || '');
        nameThePage();
        document.querySelectorAll('[data-say]').forEach(el => { el.textContent = say(el.dataset.say); });
        document.querySelectorAll('[data-letter]').forEach(el => { el.textContent = letter(el.dataset.letter); });
        document.querySelectorAll('[data-label]').forEach(el => { el.setAttribute('aria-label', say(el.dataset.label)); });
        SceneToolbar.relabel(document);
        panels.relabel();
        document.querySelectorAll('#toolbar [data-language]').forEach(el => el.setAttribute('aria-pressed', String(el.dataset.language === SceneI18n.language)));
        const go = document.getElementById('goto'), areas = S.focus_areas || [];
        go.closest('label').hidden = !areas.length || localHole;
        document.querySelector('#toolbar .search').hidden = localHole;
        const chosen = go.value;
        go.innerHTML = (openingArea < 0 ? '<option value="-1">—</option>' : '') + areas.map((a, i) => `<option value="${i}">${escapeHTML(say(a.name))}</option>`).join('');
        go.value = chosen || String(openingArea);
        fitList(go);
        menuLists(toolbar);
    }
    // A list whose choices open as Blueprint's menu (the style's appearance: base-select) is as wide
    // as the choice it shows, where the browser's own list is as wide as its longest; Go to keeps the
    // width of its longest area's name, so the toolbar does not move as the reader goes from one area
    // to another.
    function fitList(select) {
        const style = getComputedStyle(select), context = document.createElement('canvas').getContext('2d');
        if (!context || style.display === 'none')
            return;
        context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
        const widest = Math.max(0, ...Array.from(select.options, option => context.measureText(option.text).width));
        const sides = ['paddingLeft', 'paddingRight', 'borderLeftWidth', 'borderRightWidth'];
        select.style.width = `${Math.ceil(widest + sides.reduce((sum, side) => sum + (parseFloat(style[side]) || 0), 0))}px`;
    }
    // The part of the canvas no panel covers: right of the action bar and the panel open beside it,
    // between the toolbar and the status bar, in normalised device coordinates, which the opening
    // view and Go to frame within.
    function openArea() {
        const host = canvas.getBoundingClientRect(), w = Math.max(1, host.width), h = Math.max(1, host.height);
        const edge = (id) => { const element = document.getElementById(id); if (!element || element.hidden || element.style.display === 'none')
            return null; const box = element.getBoundingClientRect(); return box.width > 0 && box.height > 0 ? box : null; };
        const side = ['action-bar', 'dock'].map(edge).reduce((most, box) => box ? Math.max(most, box.right - host.left) : most, 0), bar = edge('toolbar'), status = edge('coords'), margin = 12;
        const left = side + margin, top = bar ? bar.bottom - host.top + margin : margin, bottom = status ? status.top - host.top - margin : h - margin, right = w - margin;
        if (right - left < w * 0.3 || bottom - top < h * 0.3)
            return [-1, -1, 1, 1];
        return [left / w * 2 - 1, 1 - bottom / h * 2, right / w * 2 - 1, 1 - top / h * 2];
    }
    // The tools' panels and the isolation banner stand in the middle of the part of the page the
    // action bar and its panel leave free, so that they cover neither.
    function freeLeft() {
        const side = ['action-bar', 'dock'].map(id => document.getElementById(id)).filter(element => !element.hidden).reduce((most, element) => Math.max(most, element.getBoundingClientRect().right), 0);
        document.documentElement.style.setProperty('--free-left', `${Math.round(side)}px`);
    }
    // Points scene-relative in displayed metres, as the camera works.
    const displayed = (e, n, z) => [e - O[0], n - O[1], (z - O[2]) * vexag];
    // The licence as the view opens on it: its boundary on the ground, or the ground grid's extent
    // where it records none, takes OPENING_FILL of the open part of the canvas across or up, at the
    // oblique angle, and the box everything is drawn in (the ground grid down to the floor) fits
    // within it, so the reader opens on the licence rather than on the dark around it.
    const OPENING_FILL = 0.8, BOX_FILL = 0.94;
    function openingView() {
        camera.reset();
        const ring = (S.boundary || []).flat();
        const licence = (ring.length ? ring : [[GEXT[0], GEXT[1]], [GEXT[2], GEXT[1]], [GEXT[2], GEXT[3]], [GEXT[0], GEXT[3]]]).map(([e, n]) => displayed(e, n, GZ(e, n)));
        const box = sceneCorners().map(p => [p[0], p[1], p[2]]);
        camera.fit([{ points: licence, fill: OPENING_FILL }, { points: box, fill: BOX_FILL }], canvas.clientWidth / Math.max(1, canvas.clientHeight), openArea());
        camera.keepHome();
    }
    // Go to frames the area's ground and the ground beneath it down to the core depth the bodies are
    // drawn to, as the opening view frames the licence.
    document.getElementById('goto').addEventListener('change', e => {
        const a = (S.focus_areas || [])[+e.target.value];
        if (!a)
            return;
        const [w, s, east, n] = a.bounds;
        const corners = [[w, s], [east, s], [east, n], [w, n]], depth = Math.max(FLOOR_M, 0);
        camera.fit([{ points: corners.flatMap(([x, y]) => [displayed(x, y, GZ(x, y)), displayed(x, y, GZ(x, y) - depth)]), fill: OPENING_FILL }], canvas.clientWidth / Math.max(1, canvas.clientHeight), openArea());
        draw();
    });
    document.querySelectorAll('#toolbar [data-view]').forEach(button => button.addEventListener('click', () => { const [yaw, pitch] = VIEWS[button.dataset.view]; camera.orient(yaw, pitch); draw(); }));
    document.getElementById('view-reset').addEventListener('click', () => { openingView(); const go = document.getElementById('goto'); if (openingArea >= 0)
        go.value = String(openingArea); draw(); });
    document.querySelectorAll('#toolbar [data-language]').forEach(button => button.addEventListener('click', () => SceneI18n.set(button.dataset.language)));
    function buildAbout() {
        const about = document.getElementById('about');
        about.innerHTML = `<h2>${escapeHTML(say(S.title || S.project || ''))}</h2><div class="grpnote">${escapeHTML(say(S.status || ''))} · ${escapeHTML(say('Run'))} ${escapeHTML(S.run_id)}</div>`
            + `<div class="grpnote"><b>${escapeHTML(say('Controls'))}</b><br>${escapeHTML(say('Left-drag: rotate | Right-drag / Shift-drag / middle-drag: pan | Wheel: zoom | R: reset view | H: panels'))}<br>${escapeHTML(say('? lists the keyboard shortcuts.'))}<br>${escapeHTML(say('Click a feature for its details. Esc returns to the overview.'))}<br>${escapeHTML(format('Move the pointer over a hole, trench, body or line for a card of its name and key values, listing whatever else lies under the pointer, which {0} steps through; a click opens the details of the one the card shows, and the layer tree opens them too.', SceneHover.STEP))}</div>`
            + `<section id="scene-qualifications"><div class="grp">${escapeHTML(say('Notes'))}</div>${qualifications()}</section>`
            + `<div class="grpnote credits">${escapeHTML(say('Icons and interface colours: Blueprint, by Palantir Technologies, under the Apache License 2.0.'))}</div><button type="button" id="about-close">${escapeHTML(say('Close'))}</button>` + (localHole ? '' : `<button type="button" id="about-guide">${escapeHTML(say('Show the guide'))}</button>`);
        document.getElementById('about-close').addEventListener('click', () => about.close());
        document.getElementById('about-guide')?.addEventListener('click', () => { about.close(); guide?.show(); });
    }
    document.getElementById('about-open').addEventListener('click', () => { const about = document.getElementById('about'); if (typeof about.showModal === 'function')
        about.showModal();
    else
        about.setAttribute('open', ''); });
    // The keyboard's shortcuts, listed on ? as Blueprint's hotkeys dialog lists them: each group of
    // keys where they work, each key a key cap beside what it does. They are the keys the page and
    // its panels already answer; the list is written in the page's language.
    const SHORTCUTS = [
        ['Anywhere in the view', [[['?'], 'Show the keyboard shortcuts'], [['H'], 'Show or hide the panel'], [['R'], 'Back to the opening view'],
                [['Esc'], 'Close the details, the menu or the isolation, or clear the measured points'], [[SceneHover.STEP], 'Step through the features under the pointer; with Shift, back'],
                [['B'], 'Show or hide the ranked anomaly bodies']]],
        ['The strip of panels', [[['↑', '↓'], 'Move to the next or last panel'], [['Home', 'End'], 'Move to the first or last panel'], [['Enter'], 'Open or close the panel'], [['Esc'], 'Close the panel']]],
        ['The layer tree', [[['↓', '↑'], 'Move to the next or last heading or control shown'], [['→'], 'Open a group, or move into it'], [['←'], 'Fold a group, or move out to its heading'],
                [['Space'], 'Tick or untick'], [['Esc'], 'Clear the filter']]],
        ['The search box', [[['↓', '↑'], 'Mark the next or last match'], [['Enter'], 'Show the marked match'], [['Esc'], 'Close the list, then empty the box']]],
        ['The legend', [[['Enter'], 'Hide or show the layers of the entry'], [['Space'], 'Hide or show the layers of the entry']]],
    ];
    function buildShortcuts() {
        const dialog = document.getElementById('shortcuts');
        dialog.innerHTML = `<h2 id="shortcuts-title">${escapeHTML(say('Keyboard shortcuts'))}</h2>` + SHORTCUTS.map(([group, keys]) => `<div class="grp">${escapeHTML(say(group))}</div>`
            + keys.map(([caps, does]) => `<div class="hotkey"><span>${escapeHTML(say(does))}</span><span class="combo">${caps.map(cap => `<kbd>${escapeHTML(say(cap))}</kbd>`).join('')}</span></div>`).join('')).join('')
            + `<button type="button" id="shortcuts-close">${escapeHTML(say('Close'))}</button>` + (localHole ? '' : `<button type="button" id="shortcuts-guide">${escapeHTML(say('Show the guide'))}</button>`);
        document.getElementById('shortcuts-close').addEventListener('click', () => dialog.close());
        document.getElementById('shortcuts-guide')?.addEventListener('click', () => { dialog.close(); guide?.show(); });
    }
    function openShortcuts() {
        const dialog = document.getElementById('shortcuts');
        if (dialog.open)
            return;
        if (typeof dialog.showModal === 'function')
            dialog.showModal();
        else
            dialog.setAttribute('open', '');
    }
    // The status bar: coordinate system, the ground under the cursor and the vertical exaggeration.
    // The point under the pointer and the layer drawn there follow the pointer as it moves, read once
    // a frame with what lies under it (SceneHover's read): waiting for the pointer to rest before
    // reading, as the view once did, left the reading still while it moved (the owner's report of 2
    // December 2026).
    let cursorLayer = '';
    let cursor = null;
    function grouped(v) { return Math.round(v).toLocaleString('en-US'); }
    // Each fact a span of its own, which the style parts with a thin rule; the point under the
    // cursor, the one that changes, in the brighter text.
    function updateStatus() {
        const el = document.getElementById('coords');
        const span = (text, className = '') => { const item = document.createElement('span'); item.textContent = text; if (className)
            item.className = className; return item; };
        if (localHole) {
            el.replaceChildren(...format('LOCAL metres | X {0}..{1} Y {2}..{3} Z {4}..{5} | Relative origin, not surveyed RL | vertical x{6}', B.emin.toFixed(0), B.emax.toFixed(0), B.nmin.toFixed(0), B.nmax.toFixed(0), B.zmin.toFixed(0), B.zmax.toFixed(0), vexag.toFixed(1)).split(' | ').map(text => span(text)));
            return;
        }
        const here = cursor ? `${letter('E')} ${grouped(cursor[0] + O[0])}  ${letter('N')} ${grouped(cursor[1] + O[1])}  ${say('RL')} ${(cursor[2] + O[2]).toFixed(0)} m` : '—';
        const reading = cursor ? cursorReading(cursor) : '', below = cursor ? belowGround(cursor) : '';
        el.replaceChildren(span(SceneTools.crsName(S)), ...(heights() ? [span(heights())] : []), span(`${say('Cursor')}: ${here}`, cursor ? 'here' : ''), ...(below ? [span(below, 'here depth')] : []), ...(reading ? [span(reading, 'here value')] : []), span(`${say('VE')} ×${vexag.toFixed(1)}`));
    }
    // How far the point lies below the ground the view draws at its easting and northing (the
    // terrain grid's flat triangles, drawnZ), to the metre; nothing beyond the terrain grid.
    function belowGround(point) {
        if (!GRID)
            return '';
        const east = point[0] + O[0], north = point[1] + O[1], g = GRID, last = g.x.length - 1, top = g.y.length - 1;
        if (east < g.x[0] || east > g.x[last] || north < g.y[0] || north > g.y[top])
            return '';
        const depth = Math.round(drawnZ(east, north) - (point[2] + O[2]));
        return depth === 0 ? say('at the ground') : depth > 0 ? format('{0} m below ground', grouped(depth)) : format('{0} m above ground', grouped(-depth));
    }
    // What is drawn under the pointer, nearest the eye: the terrain, a shell's or body's name, a
    // surface's, section's or trench's name, a model's value on a section cut through it.
    function cursorReading(point) {
        if (cursorLayer === 'ground')
            return say('Terrain');
        if (cursorLayer.startsWith('body:'))
            return solidName(cursorLayer);
        if (cursorLayer.startsWith('geology:'))
            return geoMeshes[+cursorLayer.slice(8)].name;
        if (cursorLayer === 'section')
            return sections?.reading(point) ?? '';
        // A trench is named by its details' key (trench:<i>), a section or a marker set by its layer's.
        const layer = cursorLayer.startsWith('trench:') ? `textured:${cursorLayer.slice(7)}` : cursorLayer;
        if (layer.startsWith('textured:')) {
            const record = S.textured[+layer.slice(9)], trench = record.trench;
            if (trench)
                return `${trench.id} · ${say(trench.proposed ? 'Proposed trench' : trench.historical ? 'Historical trench' : 'Dug trench')}`;
            return `${say(record.group || record.name)} · ${say('image')}`;
        }
        if (cursorLayer.startsWith('hole:'))
            return `${S.drillholes[+cursorLayer.slice(5)].id} · ${say('Drill hole')}`;
        // A drill log, a core pXRF track or a point log is named by its details' key.
        const log = /^(interval|point|track):/.test(cursorLayer) ? drillLogs.picks.find(p => p.key === cursorLayer) : undefined;
        if (log?.hole != null)
            return `${S.drillholes[log.hole].id} · ${say('Drill hole')}`;
        if (log)
            return say('Drill hole');
        return '';
    }
    // What the heights are measured from, where the terrain declares it.
    function heights() { const d = S.frame && S.frame.vertical_datum; return d ? `${say('RL')} ${d}` : ''; }
    // North arrow and scale bar, both read at the point the camera looks at.
    let compassAngle = 0, scaleState = null;
    function updateCompass() {
        const box = document.getElementById('compass');
        if (localHole) {
            box.hidden = true;
            return;
        }
        const t = camera.target, c = [t[0] + O[0], t[1] + O[1], t[2] / vexag + O[2]], L = Math.max(1, span / 20);
        const p0 = project(c[0], c[1], c[2]), pn = project(c[0], c[1] + L, c[2]), pe = project(c[0] + L, c[1], c[2]);
        if (!p0 || !pn || !pe)
            return;
        compassAngle = Math.atan2(pn.x - p0.x, -(pn.y - p0.y));
        document.getElementById('north-arrow').setAttribute('transform', `rotate(${(compassAngle * 180 / Math.PI).toFixed(1)})`);
        const perMetre = Math.max(Math.hypot(pe.x - p0.x, pe.y - p0.y), Math.hypot(pn.x - p0.x, pn.y - p0.y)) / L, length = SceneTools.niceLength(110 / perMetre);
        if (!length || !isFinite(perMetre))
            return;
        scaleState = { px: length * perMetre, label: length >= 1000 ? `${length / 1000} km` : `${length} m` };
        document.getElementById('scale-bar').style.width = `${scaleState.px.toFixed(0)}px`;
        document.getElementById('scale-text').textContent = `${scaleState.label} · ${say('scale at the view centre')}`;
    }
    // The overview map (SceneMinimap), a panel of the action bar: the licence in plan with its
    // outlines, the camera and the ground it sees. A click there looks at that place. A local hole
    // log has no plan to show, and its bar offers no map.
    const minimapHost = document.getElementById('minimap');
    function mapExtent() {
        const points = (S.boundary || []).flat();
        if (!points.length)
            return GEXT;
        const box = points.reduce((b, p) => [Math.min(b[0], p[0]), Math.min(b[1], p[1]), Math.max(b[2], p[0]), Math.max(b[3], p[1])], [Infinity, Infinity, -Infinity, -Infinity]), pad = 0.03 * Math.max(box[2] - box[0], box[3] - box[1]);
        return [box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad];
    }
    const minimap = localHole ? null : SceneMinimap.create(minimapHost, mapExtent(), (e, n) => { camera.lookAt([e - O[0], n - O[1], (GZ(e, n) - O[2]) * vexag]); draw(); });
    // The licence boundary over the sub-areas' outlines and the IP lines, each in its own colour and
    // pattern (the sub-areas' dashed), whether or not the 3-D view shows them.
    function minimapLines() {
        const lines = [];
        (S.overlays || []).forEach((ov, oi) => {
            if (ov.label_role !== 'area' && ov.label_role !== 'line')
                return;
            const rings = Array.isArray(ov.rings) ? ov.rings : overlayRings[oi];
            if (!rings)
                return;
            const colours = {};
            ov.classes.forEach(c => { colours[c.key] = c.colour; });
            rings.forEach(r => { const colour = colours[r.cls] || sceneStyle.outline_fallback; lines.push({ points: r.pts, colour: css(colour), width: 1.2, dashed: ov.line_style === 'dashed', chip: SceneLines.dark(colour) }); });
        });
        (S.boundary || []).forEach(ring => lines.push({ points: ring, colour: css(sceneStyle.boundary), width: 1.5, chip: SceneLines.dark(sceneStyle.boundary) }));
        return lines;
    }
    // Where the camera stands and the ground its view takes in: each corner of the view's sight
    // carried to the level of the point it looks at, or three spans out where it never reaches it.
    function minimapCamera(view, aspect) {
        const t = camera.target, distance = camera.distance, right = [view[0], view[4], view[8]], up = [view[1], view[5], view[9]], back = [view[2], view[6], view[10]];
        const eye = t.map((v, i) => v + back[i] * distance), half = Math.tan(camera.fov / 2);
        const [shiftX, shiftY] = camera.shift, footprint = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([sx, sy]) => {
            const dir = [0, 1, 2].map(i => -back[i] + right[i] * (sx - shiftX) * half * aspect + up[i] * (sy - shiftY) * half);
            let reach = 3 * span / Math.hypot(dir[0], dir[1], dir[2]);
            if (dir[2] < -1e-9) {
                const hit = (t[2] - eye[2]) / dir[2];
                if (hit > 0)
                    reach = Math.min(reach, hit);
            }
            return [eye[0] + dir[0] * reach + O[0], eye[1] + dir[1] * reach + O[1]];
        });
        return { eye: [eye[0] + O[0], eye[1] + O[1]], target: [t[0] + O[0], t[1] + O[1]], footprint };
    }
    // Slice: a slab of chosen strike, dip, position and thickness, everything above an elevation cut
    // away, or neither with a 3-D model drawn a depth below the ground. Every drawn, picked and
    // measured fragment obeys it. A model chosen (``sliceModel``) is drawn on the slab's middle, on
    // the cut or at the depth, from its own cells (SceneSection).
    let slicing = false, sliceMode = 'off', sliceAz = 0, sliceDip = 90, sliceOffset = 0, sliceWidth = 100, sliceZ = Math.round(SZ), sliceDepth = 100, sliceCentre = null, sliceModel = '';
    const viewCentre = () => [camera.target[0], camera.target[1], camera.target[2] / vexag];
    function updateClip() { if (sliceMode === 'vertical') {
        if (!sliceCentre)
            sliceCentre = viewCentre();
        clip = SceneTools.slab(sliceAz, sliceCentre, sliceOffset, sliceWidth, sliceDip);
    }
    else if (sliceMode === 'horizontal')
        clip = { mode: 2, z: sliceZ - O[2] };
    else
        clip = { mode: 0 }; }
    function dipText(dip) { if (dip === 90)
        return say('vertical'); const d = SceneTools.dipOf(sliceAz, dip); return format('{0}° towards {1}', d.dip, `${Math.round(d.toward)}°`); }
    function renderSlice() {
        const box = document.getElementById('slice-panel');
        box.hidden = !slicing;
        document.getElementById('tool-slice').setAttribute('aria-pressed', String(slicing));
        if (!slicing)
            return;
        const reach = Math.max(100, Math.round(span)), top = Math.ceil(TER ? Math.max(TER.max, B.zmax) : B.zmax), bottom = Math.floor(B.zmin), deepest = Math.max(100, Math.round(B.zmax - B.zmin));
        const option = (value, label) => `<option value="${value}"${sliceMode === value ? ' selected' : ''}>${escapeHTML(say(label))}</option>`;
        box.innerHTML = `<label>${escapeHTML(say('Slice'))} <select id="slice-mode">${option('off', 'Off')}${option('vertical', 'Section')}${option('horizontal', 'Horizontal cut')}${MODELS.length ? option('depth', 'Depth below ground') : ''}</select></label>`
            + `<div ${sliceMode === 'vertical' ? '' : 'hidden'}><label>${escapeHTML(say('Azimuth'))} <input id="slice-az" type="range" min="0" max="179" step="1" value="${sliceAz}"><span>${sliceAz}°</span></label>`
            + `<label>${escapeHTML(say('Dip'))} <input id="slice-dip" type="range" min="0" max="180" step="1" value="${sliceDip}"><span>${escapeHTML(dipText(sliceDip))}</span></label>`
            + `<label>${escapeHTML(say('Position'))} <input id="slice-pos" type="range" min="${-reach}" max="${reach}" step="${Math.max(1, Math.round(reach / 400))}" value="${sliceOffset}"><span>${sliceOffset} m</span></label>`
            + `<label>${escapeHTML(say('Thickness'))} <input id="slice-width" type="range" min="5" max="${Math.max(50, Math.round(reach / 2))}" step="5" value="${sliceWidth}"><span>${sliceWidth} m</span></label>`
            + `<button type="button" id="slice-centre">${escapeHTML(say('Through the view centre'))}</button> <button type="button" id="slice-face">${escapeHTML(say('Face the section'))}</button></div>`
            + `<div ${sliceMode === 'horizontal' ? '' : 'hidden'}><label>${escapeHTML(say('Elevation'))} <input id="slice-z" type="range" min="${bottom}" max="${top}" step="1" value="${sliceZ}"><span>${escapeHTML(say('RL'))} ${sliceZ} m</span></label></div>`
            + `<div ${sliceMode === 'depth' ? '' : 'hidden'}><label>${escapeHTML(say('Depth'))} <input id="slice-depth" type="range" min="0" max="${deepest}" step="5" value="${sliceDepth}"><span>${sliceDepth} m</span></label></div>`
            + (MODELS.length ? `<label>${escapeHTML(say('Model'))} <select id="slice-model">${SceneSection.options(MODELS, S.bodies, sliceModel, 'None')}</select><span></span></label>`
                + `<div class="note" ${sliceModel ? '' : 'hidden'}>${escapeHTML(say("Drawn as its model's cells: each cell a flat block of its own value's colour, nothing interpolated, over every cell of its run up to the ground. The cells beyond the depth of investigation are faint and the black line steps along their boundary with the cells inside it; the section goes on below it."))}</div><div class="note" id="slice-model-status"></div>` : '');
        const live = (id, set, text) => { const input = document.getElementById(id); input.addEventListener('input', () => { set(+input.value); input.nextElementSibling.textContent = text(+input.value); updateClip(); requestDraw(); }); };
        document.getElementById('slice-mode').addEventListener('change', e => { sliceMode = e.target.value; updateClip(); renderSlice(); draw(); });
        document.getElementById('slice-model')?.addEventListener('change', e => { sliceModel = e.target.value; renderSlice(); draw(); });
        if (sliceMode === 'vertical') {
            live('slice-az', v => { sliceAz = v; }, v => `${v}°`);
            live('slice-dip', v => { sliceDip = v; }, dipText);
            live('slice-pos', v => { sliceOffset = v; }, v => `${v} m`);
            live('slice-width', v => { sliceWidth = v; }, v => `${v} m`);
            document.getElementById('slice-az').addEventListener('input', () => { document.getElementById('slice-dip').nextElementSibling.textContent = dipText(sliceDip); });
            document.getElementById('slice-centre').addEventListener('click', () => { sliceCentre = viewCentre(); sliceOffset = 0; updateClip(); renderSlice(); draw(); });
            // Faces the section square on: a dipping one from above it, a vertical one level.
            document.getElementById('slice-face').addEventListener('click', () => {
                if (clip.mode !== 1)
                    return;
                const nz = clip.nz ?? 0, toward = nz < 0 ? 1 : -1;
                camera.orient(nz ? Math.atan2(toward * clip.n[0], toward * clip.n[1]) : Math.atan2(clip.n[0], clip.n[1]), nz ? Math.atan2(Math.hypot(clip.n[0], clip.n[1]), Math.abs(nz) / vexag) : 1.5707);
                draw();
            });
        }
        if (sliceMode === 'horizontal')
            live('slice-z', v => { sliceZ = v; }, v => `${say('RL')} ${v} m`);
        if (sliceMode === 'depth')
            live('slice-depth', v => { sliceDepth = v; }, v => `${v} m`);
        sectionStatus();
        fillRanges(box);
        menuLists(box);
    }
    document.getElementById('tool-slice').addEventListener('click', () => { slicing = !slicing; if (!slicing) {
        sliceMode = 'off';
        updateClip();
    } renderSlice(); draw(); });
    // The 3-D models' own cells, drawn as a section on the slice (SceneSection) or whole at or above
    // a cutoff (SceneVolume), each made when first asked for.
    const MODELS = S.models || [];
    let sections = null, volumes = null;
    function sectionLayer() { return sections ??= SceneSection.create(threeEngine().layers, MODELS, S.bodies, SHELL_SCALES, O, { at: drawnZ, columns: GRID && { x: GRID.x, y: GRID.y } }, () => draw()); }
    function volumeLayer() { return volumes ??= SceneVolume.create(threeEngine().layers, MODELS, S.bodies, SHELL_SCALES, O, () => draw()); }
    function sectionStatus() { const note = document.getElementById('slice-model-status'); if (note)
        note.textContent = sections?.status() ?? ''; }
    // Volume: a 3-D model's cells at or above a cutoff, the panel redrawn when the model's cells
    // arrive (``volumeShown``, the model and state it was drawn for).
    let volumeOpen = false, volumeModel = '', volumeCutoff = null, volumeShown = '';
    // The panel is drawn from the volume as the page's state has it now.
    const volumeState = () => ({ model: volumeOpen ? volumeModel : '', cutoff: volumeCutoff, stretched: sectionStretch });
    function renderVolume() {
        const box = document.getElementById('volume-panel');
        box.hidden = !volumeOpen;
        document.getElementById('tool-volume').setAttribute('aria-pressed', String(volumeOpen));
        if (!volumeOpen)
            return;
        const layer = volumeLayer();
        layer.sync(volumeState());
        volumeShown = `${layer.drawn()}|${layer.status()}`;
        layer.panel(box, (next, again) => { if (next.model !== undefined) {
            volumeModel = next.model;
            volumeCutoff = null;
        } if (next.cutoff !== undefined)
            volumeCutoff = next.cutoff; draw(); if (again)
            renderVolume(); });
        fillRanges(box);
        menuLists(box);
    }
    // Draws the sections and volumes the reader has asked for, before the frame is drawn.
    function syncModels() {
        if (sections || slicing && sliceModel)
            sectionLayer().sync({ model: slicing ? sliceModel : '', clip, depth: slicing && sliceMode === 'depth' ? sliceDepth : null, stretched: sectionStretch });
        if (volumes || volumeModel)
            volumeLayer().sync(volumeState());
        sectionStatus();
        if (volumeOpen && volumes && `${volumes.drawn()}|${volumes.status()}` !== volumeShown)
            renderVolume();
        const legendKey = modelsDrawn().join('\n');
        if (legendKey !== modelsInLegend) {
            modelsInLegend = legendKey;
            updateLegend();
        }
    }
    // The models a section or a volume is drawn of, whose colours the legend explains, and those it
    // was last drawn with.
    let modelsInLegend = '';
    function modelsDrawn() { return [...new Set([sections?.drawn() || '', volumes?.drawn() || ''])].filter(Boolean); }
    {
        const tool = document.getElementById('tool-volume');
        tool.hidden = !MODELS.length;
        tool.addEventListener('click', () => { volumeOpen = !volumeOpen; renderVolume(); draw(); });
    }
    // Measure: two clicks on anything drawn give the distance between them, its horizontal and
    // vertical parts, and its bearing and plunge.
    let measuring = false, measurePoints = [], measureMessage = '', press = null;
    function renderMeasure() {
        const box = document.getElementById('measure-panel');
        box.hidden = !measuring;
        document.getElementById('tool-measure').setAttribute('aria-pressed', String(measuring));
        if (!measuring)
            return;
        const row = (key, value) => `<dt>${escapeHTML(say(key))}</dt><dd>${escapeHTML(value)}</dd>`, point = (q) => `${letter('E')} ${(q[0] + O[0]).toFixed(1)}  ${letter('N')} ${(q[1] + O[1]).toFixed(1)}  ${say('RL')} ${(q[2] + O[2]).toFixed(1)}`;
        let html = `<b>${escapeHTML(say('Measure'))}</b> <button type="button" id="measure-clear">${escapeHTML(say('Clear'))}</button>`;
        html += `<div id="measure-prompt">${escapeHTML(measureMessage || say(measurePoints.length === 1 ? 'Click the second point.' : 'Click two points on the view.'))}</div>`;
        let rows = '';
        measurePoints.forEach((q, i) => { rows += row(i ? 'B' : 'A', point(q)); });
        if (measurePoints.length === 2) {
            const r = SceneTools.measure(measurePoints[0], measurePoints[1]);
            rows += row('Slope distance', `${r.slope.toFixed(1)} m`) + row('Horizontal distance', `${r.horizontal.toFixed(1)} m`) + row('Vertical difference', `${r.vertical >= 0 ? '+' : ''}${r.vertical.toFixed(1)} m`) + row('Azimuth', r.azimuth == null ? '—' : `${r.azimuth.toFixed(1)}°`) + row('Plunge', `${r.plunge.toFixed(1)}°`);
        }
        if (rows)
            html += `<dl id="measure-result">${rows}</dl>`;
        box.innerHTML = html;
        document.getElementById('measure-clear').addEventListener('click', () => { measurePoints = []; measureMessage = ''; renderMeasure(); draw(); });
    }
    function measureAt(x, y) {
        const q = pointAt(x, y);
        if (!q) {
            measureMessage = say('Nothing drawn under the cursor.');
            renderMeasure();
            return null;
        }
        if (measurePoints.length === 2)
            measurePoints = [];
        measurePoints.push(q);
        measureMessage = '';
        renderMeasure();
        draw();
        return q;
    }
    canvas.addEventListener('pointerdown', e => { press = [e.clientX, e.clientY]; });
    canvas.addEventListener('click', e => { if (!measuring || !press || Math.hypot(e.clientX - press[0], e.clientY - press[1]) > 4)
        return; measureAt(e.clientX, e.clientY); });
    document.getElementById('tool-measure').addEventListener('click', () => { measuring = !measuring; if (!measuring) {
        measurePoints = [];
        measureMessage = '';
    } renderMeasure(); draw(); });
    // The hole sketch (SceneSketch): a collar placed on the ground, a straight hole turned, tilted and
    // lengthened, and what of the bodies shown it would pass through. It and the tape share the
    // view's clicks, so opening either closes the other.
    const sketch = SceneSketch.install({ scene: S, canvas, button: document.getElementById('tool-sketch'), panel: document.getElementById('sketch-panel'),
        pick: threePick, ground: (east, north) => { if (!TER)
            return SZ; const z = groundUnder(east - O[0], north - O[1]); return z === null ? null : z / vexag + O[2]; },
        engine: threeEngine, name: solidName, changed: () => draw(), opened: () => { if (measuring)
            document.getElementById('tool-measure').click(); } });
    document.getElementById('tool-measure').addEventListener('click', () => { if (measuring)
        sketch.close(); });
    // A right-click (a right press released where it was pressed, since a right drag pans) or a long
    // press on a shell or surface opens a small menu to isolate it, or to show all while one is.
    const LONG_PRESS_MS = 550;
    const menu = document.getElementById('context-menu');
    let secondaryPress = null, longPress = null;
    function closeMenu() { menu.hidden = true; menu.replaceChildren(); }
    function openMenu(x, y) {
        if (!inspector || !currentMvp || contextLost)
            return;
        const entry = inspector.pick(x, y, key => key.startsWith('body:') || key.startsWith('geology:')), items = entry ? isolationActions(entry.key) : isolated ? [{ label: 'Show all', run: showAll }] : [];
        closeMenu();
        if (!items.length)
            return;
        if (entry) {
            const [kind, index] = entry.key.split(':'), name = document.createElement('div');
            name.className = 'name';
            name.textContent = kind === 'body' ? shellName(S.bodies[+index]) : geoMeshes[+index].name;
            menu.append(name);
        }
        for (const item of items) {
            const button = document.createElement('button');
            button.type = 'button';
            button.setAttribute('role', 'menuitem');
            button.textContent = say(item.label);
            button.addEventListener('click', () => { closeMenu(); item.run(); });
            menu.append(button);
        }
        menu.style.left = `${Math.min(x, window.innerWidth - 200)}px`;
        menu.style.top = `${Math.min(y, window.innerHeight - 120)}px`;
        menu.hidden = false;
    }
    document.addEventListener('pointerdown', e => { if (!menu.contains(e.target))
        closeMenu(); });
    canvas.addEventListener('pointerdown', e => {
        if (e.button === 2)
            secondaryPress = [e.clientX, e.clientY];
        if (e.pointerType === 'touch' || e.pointerType === 'pen') {
            if (longPress)
                clearTimeout(longPress.timer);
            const x = e.clientX, y = e.clientY;
            longPress = { x, y, timer: setTimeout(() => { longPress = null; openMenu(x, y); }, LONG_PRESS_MS) };
        }
    });
    window.addEventListener('pointermove', e => { if (longPress && Math.hypot(e.clientX - longPress.x, e.clientY - longPress.y) > 8) {
        clearTimeout(longPress.timer);
        longPress = null;
    } });
    window.addEventListener('pointerup', e => {
        if (longPress) {
            clearTimeout(longPress.timer);
            longPress = null;
        }
        if (e.button === 2 && secondaryPress && Math.hypot(e.clientX - secondaryPress[0], e.clientY - secondaryPress[1]) <= 4)
            openMenu(e.clientX, e.clientY);
        if (e.button === 2)
            secondaryPress = null;
    });
    window.addEventListener('pointercancel', () => { if (longPress) {
        clearTimeout(longPress.timer);
        longPress = null;
    } secondaryPress = null; });
    // Snapshot (SceneSnapshot): the view as drawn, at the screen's size or larger for a print, with
    // its labels, title, coordinate system, north arrow, scale bar and the legend's entries.
    SceneSnapshot.install({ canvas, engine: () => three, draw, toast: (message, icon) => toaster.show(message, icon),
        button: document.getElementById('tool-snapshot'), more: document.getElementById('tool-snapshot-size'), menu: document.getElementById('snapshot-menu'),
        name: () => `${String(S.project || 'view').replace(/[^A-Za-z0-9]+/g, '_')}_3D_View_${new Date().toISOString().slice(0, 10)}`,
        state: () => ({ title: say(S.title || S.project || ''), facts: `${SceneTools.crsName(S)}${heights() ? ' · ' + heights() : ''} · ${say('VE')} ×${vexag.toFixed(1)} · ${new Date().toISOString().slice(0, 10)}`, north: letter('N'), compass: compassAngle, scale: scaleState }),
        legend: () => { updateLegend(); return document.getElementById('legend-layers'); } });
    // The details panel's overview, while no feature's details are open, in the language chosen.
    function renderOverview() { const overview = document.getElementById('scene-overview'); if (overview)
        overview.innerHTML = `<div class="note">${escapeHTML(say('Click a feature for its details. Esc returns to the overview.'))}</div>`; }
    window.addEventListener('keydown', e => {
        if (e.target.closest?.('input,select,textarea'))
            return;
        if (e.key === 'h' || e.key === 'H')
            panels.toggle();
        if ((e.key === 'b' || e.key === 'B') && !e.ctrlKey && !e.metaKey && !e.altKey && bodyList.any)
            panels.show(panels.open === 'bodies' ? null : 'bodies');
        if (e.key === '?') {
            openShortcuts();
            e.preventDefault();
        }
        // Unlimited zoom makes it easy to end up nowhere; R comes back to the opening view.
        if (e.key === 'r' || e.key === 'R') {
            openingView();
            draw();
        }
        if (e.key === 'Escape' && measuring && measurePoints.length) {
            measurePoints = [];
            measureMessage = '';
            renderMeasure();
            draw();
        }
        if (e.key === 'Escape') {
            closeMenu();
            if (focused)
                leaveFocus();
            else
                showAll();
        }
    });
    function rebuildAll() { buildToolbar(); buildHud(); buildAbout(); buildShortcuts(); updateLegend(); renderOverview(); renderSlice(); renderMeasure(); renderIsolation(); closeMenu(); minimap?.relabel(); search?.relabel(); bodyList.relabel(); guide?.relabel(); }
    // The action bar's panels (ScenePanels): the layer tree, the legend, the overview map, the
    // details and the ranked anomaly bodies. A feature picked opens its details; Back, Esc or a
    // click on empty ground then returns to the panel open before it, unless the reader opened the
    // details from the bar, which they return to instead.
    // The page draws its first frame once it has started, any state it restores applied, so a panel
    // opened while it starts draws nothing, which would read the layers the page opens with before
    // the restored state replaces them.
    let detailsReturn = 'details', picking = false, started = false;
    const panels = ScenePanels.install({ bar: actionBar, dock, title: document.getElementById('dock-title'), close: document.getElementById('dock-close'),
        onChange: open => { if (open === 'details' && !picking)
            detailsReturn = 'details'; if (open === 'map')
            minimap?.redraw(); freeLeft(); if (started && !contextLost)
            draw(); } });
    if (!minimap)
        panels.offer('map', false);
    function openDetails() { if (panels.open !== 'details') {
        detailsReturn = panels.open;
        picking = true;
        panels.show('details');
        picking = false;
    } }
    function closeDetails() { if (panels.open === 'details' && detailsReturn !== 'details')
        panels.show(detailsReturn); }
    window.addEventListener('resize', freeLeft);
    buildToolbar();
    buildHud();
    buildAbout();
    buildShortcuts();
    updateLegend();
    SceneI18n.onChange(() => { rebuildAll(); draw(); });
    SceneSite.install(window.location.href);
    // A clicked shell drawn in pieces opens the piece under the pointer: where the ray meets that
    // shell alone (scene_three's pick, kept to its key), the piece of the triangle it strikes where
    // the shell is drawn as its surface, else the piece holding the cell there (scene_three's
    // pieceAt).
    // ``hit`` is where the ray meets that shell, where the page has read it already.
    function pieceUnder(key, x, y, hit) {
        const i = key.startsWith('body:') ? +key.slice(5) : -1, engine = three;
        if (!S.bodies[i]?.solid_pieces || meshes[i].geometry !== 'ready' || !engine)
            return null;
        hit ??= threePick(x, y, picked => picked === key);
        const p = hit?.point;
        const k = hit?.piece ?? (p ? engine.pieceAt(i, [p[0] + O[0], p[1] + O[1], p[2] + O[2]]) : null);
        return k == null ? null : `piece:${i}:${k}`;
    }
    inspector = SceneInspection.install({ canvas, scene: S, meshes, geoMeshes, holes, overlays: overlayFeatures, intervals: drillLogs.picks, narrow: pieceUnder, trenches: textured.filter(isTrench).map(m => ({ index: m.index, shown: () => !!texturedVisible[m.toggle], cloud: CLOUDS[cloudTrench.indexOf(m.index)] })),
        state: () => ({ visible, geoVisible, showHoles, holeShown: holeAreaShown, overlayVisible, ghost: ghostKey, blocks: bodiesAsBlocks }), sidebar: panel, active: () => !measuring, actions: key => [...cloudActions(key), ...isolationActions(key)], go: goToFeature,
        // The open feature is outlined in the view, so opening or closing its details draws it again.
        onOpen: () => { inspecting = true; openCloud(); openDetails(); updateLegend(); draw(); }, onClose: () => { if (inspecting) {
            inspecting = false;
            closeDetails();
        } updateLegend(); draw(); },
        pick: (x, y, accept) => threePick(x, y, accept ?? (() => true))?.key ?? null, chosen: (x, y) => hover.chosen(x, y), ground: drawnGroundAt });
    // What lies under the pointer (SceneHover) is read with the status bar's point, once a frame: a
    // card of the feature highlighted, its name, kind and key values, and of every feature with
    // details under the pointer, read through what three.js finds there (under).
    const finite = SceneInspection.finite;
    const metres = (value) => finite(value) ? `${value.toLocaleString('en-US', { maximumFractionDigits: 1 })} m` : say('Unknown');
    // The tree's row actions show their tooltips as the toolbar's do.
    SceneToolbar.install(hud, document.getElementById('tooltip'));
    // What the reader's actions did, said in Blueprint's toasts (SceneToast): a link or a value
    // copied, a snapshot saved.
    const toaster = SceneToast.install({ host: document.getElementById('toasts'), closeLabel: () => say('Close') });
    // A copy button of the details copies its identifier or coordinate and says so; its tooltip is
    // the toolbar's.
    {
        const details = document.getElementById('feature-inspector');
        SceneToolbar.install(details, document.getElementById('tooltip'));
        details.addEventListener('click', event => {
            const button = event.target.closest?.('button[data-copy]');
            if (!button)
                return;
            const text = button.dataset.copy;
            SceneToast.copy(text).then(copied => toaster.show(copied ? format('Copied {0}', text) : say('It could not be copied: select it instead'), copied ? 'tick-circle' : 'info-sign'));
        });
    }
    // A feature's card: its id or name, its kind and one or two key values, in the page's language.
    // A shell's card says first what a shell is, as its details do, and names the deposit-hypothesis
    // bodies the piece under the pointer (``piece``, its key) holds, from its record.
    function hoverCard(key, piece = null) {
        const [kind, first, second] = key.split(':'), index = +first;
        if (kind === 'hole') {
            const o = holes[index], h = o.h, p = h.proposal, rows = [[say('Depth'), h.collar_only ? say('Never recorded') : metres(h.depth_m)]];
            if (p)
                rows.push([say('Class'), `${say(SceneInspection.PROPOSED_CLASSES[SceneInspection.proposedClass(p)])}${p.tier && p.tier !== 'target' ? ` · ${say(SceneInspection.TIER_TAGS[p.tier])}` : ''} · #${p.rank}`]);
            else if (layerArea(h))
                rows.push([say('Area'), say(layerArea(h))]);
            return { title: h.id, kind: say(HOLE_KINDS[o.kind] || 'Drill hole'), rows };
        }
        if (kind === 'body') {
            const bd = S.bodies[index], d = bd.deposit;
            // A deposit body's card holds the first two of its details' essentials: its leading deposit
            // model and barren ground, each with its share of the weight; then a line of its geometry
            // (SceneBodyCharacteristics.hoverLine), as a shell drawn in one piece has.
            if (d) {
                const line = SceneBodyCharacteristics.hoverLine(d.characteristics, { depth_to_top_m: d.depth_from_m });
                return { title: `#${d.rank} ${SceneInspection.bodyName(d)}`, kind: say('Deposit-hypothesis body'),
                    rows: [...SceneInspection.depositEssentials(d).slice(0, 2).map(([label, value]) => [say(label), SceneInspection.value(value)]), ...(line ? [[say('Geometry'), line]] : [])] };
            }
            const rows = [];
            if (bd.scope)
                rows.push([say('Model'), scopeTitle(bd.scope, bd)]);
            if (finite(bd.depth_to_top_m))
                rows.push([say('Top depth'), metres(bd.depth_to_top_m)]);
            const k = piece?.startsWith(`piece:${index}:`) ? +piece.split(':')[2] : null, held = k == null ? [] : SceneInspection.heldBodies(S, bd, k);
            const holds = held.length ? [[say(held.length > 1 ? 'Holds anomaly bodies' : 'Holds anomaly body'), held.map(h => SceneInspection.heldBody(h.deposit)).join('; ')]] : [];
            const pieces = bd.solid_pieces, line = bd.coincidence?.characteristics ? SceneBodyCharacteristics.hoverLine(bd.coincidence.characteristics, bd.coincidence)
                : pieces?.characteristics?.length === 1 ? SceneBodyCharacteristics.hoverLine(pieces.characteristics[0], { depth_to_top_m: pieces.depth_to_top_m[0] }) : null;
            return { title: shellName(bd), kind: say(isCoincidence(index) ? 'Magnetic and chargeable coincidence' : SceneInspection.SHELL_IS), rows: [...holds, ...rows.slice(0, 2), ...(line ? [[say('Geometry'), line]] : [])] };
        }
        if (kind === 'trench') {
            const trench = S.textured[index].trench, p = trench.proposed, rows = [[say('Length'), metres(p ? p.length_m : trench.length_m)]];
            if (p)
                rows.push([say('Class'), p.trench_class ? say(SceneInspection.TRENCH_CLASSES[p.trench_class] ?? p.trench_class) : say(p.ground_kind === 'deposit body' ? SceneInspection.TIER_TAGS['deposit body'] : p.ground_kind)]);
            else
                rows.push([say('Depth'), SceneInspection.trenchDimension(trench.depth)]);
            return { title: trench.id, kind: say(trenchSubtitle(trench)), rows };
        }
        if (kind === 'overlay') {
            const ov = S.overlays[index], ring = (overlayRings[index] || [])[+second];
            if (!ring)
                return null;
            const role = labelRole(ov, ring);
            return { title: say(ring.label || ring.title || ov.name || 'Mapped feature'), kind: say(role === 'line' ? 'IP line' : ov.name || ov.title || 'Mapped feature'), rows: [] };
        }
        if (kind === 'geology')
            return { title: geoMeshes[index].name, kind: say('Geological surface'), rows: [] };
        return null;
    }
    // The card of a feature under the pointer at (x, y), where three.js found it (``hit``).
    function underCard(hit, x, y) {
        const own = hoverCard(hit.key, pieceUnder(hit.key, x, y, hit));
        if (own)
            return own;
        // A logged interval, a reading or a track: its details' title and first two rows.
        const details = inspector.entry(hit.key).details();
        return { title: SceneInspection.value(details.title), kind: say(details.subtitle || ''), rows: details.rows.slice(0, 2).map(([label, value]) => [say(label), SceneInspection.value(value)]) };
    }
    // What lies under (x, y), read once: the point and the layer the status bar reads, and the
    // features with details, the one a click opens first and the rest nearest the eye first.
    function readUnder(x, y) {
        if (!three || !currentMvp || contextLost)
            return [];
        const under = three.under(x, y), hit = firstUnder(under);
        cursor = hit?.point ?? null;
        cursorLayer = hit?.key ?? '';
        updateStatus();
        const known = inspector?.accepts;
        return under && known ? under.all(known).map(found => ({ key: found.key, card: () => underCard(found, x, y) })) : [];
    }
    const hover = SceneHover.install({ canvas, card: document.getElementById('hover-card'), read: readUnder,
        left: () => { cursor = null; updateStatus(); }, moving: () => { drawWaiting(); return !!three?.moving(); }, highlight: highlightUnder,
        open: (x, y) => { const top = document.elementFromPoint(x, y); return top === canvas || !!top?.closest('#labels'); } });
    // The search box (SceneSearch): every hole, trench, deposit body (by its id, which is the
    // inventory body it was drawn from, its run's target and its leading model), IP line and other
    // named feature of an outline layer, section and area the view holds, by id or name as recorded.
    const HOLE_KINDS = { proposed: 'Proposed drill hole', current: 'Current drill hole', historical: 'Historical drill hole' };
    const trenchSubtitle = (trench) => trench.proposed ? 'Proposed trench' : trench.historical ? 'Historical trench' : 'Dug trench';
    function searchItems() {
        const items = [], within = (area) => area ? { area } : {};
        (S.focus_areas || []).forEach((a, k) => items.push({ key: `area:${k}`, name: say(a.name), kind: 'Area', also: [a.name] }));
        holes.forEach((o, i) => items.push({ key: `hole:${i}`, name: o.h.id, kind: HOLE_KINDS[o.kind] || 'Drill hole', also: o.h.label && o.h.label !== o.h.id ? [o.h.label] : [], ...within(layerArea(o.h)) }));
        textured.forEach(m => {
            const record = S.textured[m.index];
            if (record.trench)
                items.push({ key: `trench:${m.index}`, name: record.trench.id, kind: trenchSubtitle(record.trench), ...within(m.area) });
            else if (!m.marker)
                items.push({ key: `section:${m.index}`, name: say(record.name), kind: 'Section', also: [record.name], ...within(m.area) });
        });
        S.bodies.forEach((bd, i) => { const d = bd.deposit; if (d)
            items.push({ key: `body:${i}`, name: SceneInspection.bodyName(d), kind: 'Deposit-hypothesis body', note: SceneInspection.depositLabel(d, namedDeposits.has(i)), also: [SceneInspection.depositLabel(d, namedDeposits.has(i)), d.body, ...(d.name ? [d.name] : []), d.target, ...(d.leading ? [say(d.leading.label)] : [])], ...within(layerArea(bd)) }); });
        (S.overlays || []).forEach((ov, oi) => {
            const rings = Array.isArray(ov.rings) ? ov.rings : overlayRings[oi];
            (rings || []).forEach((r, ri) => {
                const name = r.label || r.title;
                if (!name)
                    return;
                const role = labelRole(ov, r);
                if (role === 'area')
                    return;
                items.push({ key: `overlay:${oi}:${ri}`, name: say(name), kind: role === 'line' ? 'IP line' : ov.name || ov.title || 'Mapped feature', also: [name, ...(r.title && r.title !== name ? [r.title] : [])] });
            });
        });
        return items;
    }
    // Switches a layer of the tree on, through its tick as a click would, where it is off.
    function switchOn(selector) { const tick = hud.querySelector(selector); if (tick && !tick.checked) {
        tick.checked = true;
        tick.dispatchEvent(new Event('change'));
    } }
    // The points (world coordinates) a feature the search chose spans, once its layer is shown: a
    // shell's box only once its geometry is in.
    function featurePoints(key) {
        const [kind, first, second] = key.split(':'), index = +first;
        const onGround = (points) => points.map(([e, n]) => [e, n, GZ(e, n)]);
        if (kind === 'hole') {
            const o = holes[index];
            return o.path ? o.path.map(p => [p[0], p[1], p[2]]) : [[o.h.e, o.h.n, o.h.z]];
        }
        if (kind === 'trench') {
            const trench = S.textured[index].trench;
            return onGround(trench.line || trench.footprint?.line || [trench.start, trench.end]);
        }
        if (kind === 'section') {
            const box = S.textured[index].extent_m;
            return box && box.length === 6 ? [[box[0], box[1], box[2]], [box[3], box[4], box[5]]] : null;
        }
        if (kind === 'body') {
            const b = meshes[index].bounds;
            return b ? [[b[0], b[1], b[2]], [b[3], b[4], b[5]]] : null;
        }
        if (kind === 'overlay') {
            const rings = overlayRings[index] || (Array.isArray(S.overlays[index].rings) ? S.overlays[index].rings : null), ring = rings?.[+second];
            return ring ? onGround(ring.pts) : null;
        }
        return null;
    }
    // A feature too small to frame on its own (a hole, a short trench) is framed with the ground
    // FEATURE_FRAME_M across around it.
    const FEATURE_FRAME_M = 120;
    function featureCorners(points) {
        const lo = [0, 1, 2].map(k => Math.min(...points.map(p => p[k]))), hi = [0, 1, 2].map(k => Math.max(...points.map(p => p[k])));
        for (const k of [0, 1])
            if (hi[k] - lo[k] < FEATURE_FRAME_M) {
                const middle = (lo[k] + hi[k]) / 2;
                lo[k] = middle - FEATURE_FRAME_M / 2;
                hi[k] = middle + FEATURE_FRAME_M / 2;
            }
        const corners = [];
        for (const e of [lo[0], hi[0]])
            for (const n of [lo[1], hi[1]])
                for (const z of [lo[2], hi[2]])
                    corners.push(displayed(e, n, z));
        return corners;
    }
    function frameFeature(points) { camera.fit([{ points: featureCorners(points), fill: OPENING_FILL }], canvas.clientWidth / Math.max(1, canvas.clientHeight), openArea()); draw(); }
    // A choice of the search, or a link in a feature's details (the deposit body a piece of a shell
    // holds), shows the feature's layer where it is off, opens its details where it has them (so
    // the view frames it beside the details), and frames it; a shell whose geometry is still in its
    // file beside the page is framed once it is in.
    function goToFeature(key) {
        const [kind, first] = key.split(':'), index = +first;
        if (kind === 'area') {
            const go = document.getElementById('goto');
            go.value = first;
            go.dispatchEvent(new Event('change'));
            return;
        }
        if (kind === 'hole') {
            const o = holes[index], area = layerArea(o.h);
            if (!showHoles)
                switchOn('#hol');
            if (!holeAreaShown(index))
                switchOn(o.kind === 'proposed' ? `input[data-proposed="${CSS.escape(area)}"]` : `input[data-holes="${CSS.escape(area)}"]`);
        }
        if (kind === 'trench' || kind === 'section')
            switchOn(`input[data-tx="${CSS.escape(textured[index].toggle)}"]`);
        if (kind === 'body')
            switchOn(`input[data-i="${index}"]`);
        if (kind === 'overlay')
            switchOn(`input[data-ov="${index}"]`);
        if (inspector && kind !== 'section')
            inspector.inspect(key);
        let tries = 0;
        const frame = () => { const points = featurePoints(key); if (points && points.length)
            frameFeature(points);
        else if (tries++ < 100)
            setTimeout(frame, 50); };
        frame();
    }
    const search = localHole ? null : SceneSearch.install({ input: document.getElementById('search'), list: document.getElementById('search-results'), items: searchItems, choose: item => goToFeature(item.key) });
    // The ranked anomaly bodies (SceneBodyList), a panel of the action bar offered where the scene
    // holds any; a row goes to its body as a choice of the search does.
    const bodyList = SceneBodyList.install({ host: document.getElementById('bodies'), scene: S, go: goToFeature });
    SceneToolbar.install(document.getElementById('bodies'), tooltip);
    panels.offer('bodies', bodyList.any);
    // The guide for a reader opening a view for the first time (SceneGuide); a drill hole's own view
    // in local metres draws no licence for it to explain.
    const guide = localHole ? null : SceneGuide.install({ frame: document.getElementById('guide'), changed: draw });
    if (guide)
        SceneToolbar.install(document.getElementById('guide'), tooltip);
    renderOverview();
    // The page opens with the layer tree shown beside the bar, its groups folded.
    panels.show('layers');
    openingView();
    // A recorded turn, pan or zoom is replayed with the numbers and points it was made with.
    const replayable = (args) => Array.isArray(args) && args.every(arg => arg === null || Number.isFinite(arg) || (Array.isArray(arg) && arg.length === 3 && arg.every(Number.isFinite)));
    for (const [method, args] of restoredState?.cameraActions || [])
        if (['rotate', 'pan', 'zoom'].includes(method) && replayable(args))
            camera[method](...args);
    if (restoredState) {
        applyingRestoredState = true;
        for (const item of restoredState.controls || []) {
            const control = document.querySelector(item.selector);
            if (!control)
                continue;
            if (control.type === 'checkbox' || control.type === 'radio')
                control.checked = !!item.checked;
            else
                control.value = item.value;
            control.dispatchEvent(new Event(control.type === 'range' ? 'input' : 'change'));
        }
        if (restoredState.panel !== undefined)
            panels.show(typeof restoredState.panel === 'string' ? restoredState.panel : null);
        applyingRestoredState = false;
    }
    // A link to the view (SceneLink): the address records the camera, the vertical exaggeration,
    // the language, the panel open and the layers shown, each layer by a tag of what it is and only
    // where it differs from how the page opens, and so too the switches Show bodies as blocks and
    // Label every anomaly body.
    function bodyLinkKey(bd) { return ['b', bd.deposit ? `${bd.deposit.run} ${bd.deposit.target}` : '', bd.scope || '', bd.quantity || '', String(bd.level ?? ''), bd.level_kind || '', String(bd.percentile ?? ''), bd.name, ...(bd.certainty ? [bd.certainty] : [])].join('|'); }
    function linkLayers() {
        const out = [], add = (key, tick, shown) => out.push({ tag: SceneLink.tag(key), tick, shown });
        S.bodies.forEach((bd, i) => add(bodyLinkKey(bd), `input[data-i="${i}"]`, !!visible[i]));
        geoMeshes.forEach((m, i) => add(`g|${m.name}`, `input[data-g="${i}"]`, !!geoVisible[i]));
        Object.keys(texturedToggles).forEach(t => add(`t|${t}`, `input[data-tx="${CSS.escape(t)}"]`, !!texturedVisible[t]));
        CLOUDS.forEach((cloud, k) => add(`c|${cloud.block_id}`, `input[data-cloud="${k}"]`, !!cloudShown[k]));
        (S.overlays || []).forEach((ov, oi) => add(`o|${ov.name || ov.title || ''}|${layerArea(ov)}`, `input[data-ov="${oi}"]`, !!overlayVisible[oi]));
        if (AREAS.length)
            Object.keys(holeAreaOn).forEach(area => add(`h|${area}`, `input[data-holes="${CSS.escape(area)}"]`, holeAreaOn[area] !== false));
        else
            add('holes', '#hol', showHoles);
        Object.keys(proposedAreaOn).forEach(area => add(`p|${area}`, `input[data-proposed="${CSS.escape(area)}"]`, proposedAreaOn[area] !== false));
        add('boundary', '#bnd', showBoundary);
        PICTURES.forEach((record, k) => add(isPhoto(record) ? 'picture' : `picture|${record.quantity || record.name}`, `#pic-${k}`, isPhoto(record) ? pictureChosen === k : !!gridShown[k]));
        if (S.bodies.some(bd => bd.surface))
            add('blocks', '#body-blocks', bodiesAsBlocks);
        if (S.bodies.some(bd => bd.deposit))
            add('labels', '#label-all', labelEverything);
        return out;
    }
    const openedLayers = new Map(linkLayers().map(layer => [layer.tag, layer.shown]));
    // Where the camera stands, in the coordinate system's metres, as a link and a linked view say it.
    function linkPose() { const t = camera.target; return { pivot: [t[0] + O[0], t[1] + O[1], t[2] / vexag + O[2]], yaw: camera.yaw, pitch: camera.pitch, distance: camera.distance, shift: camera.shift }; }
    function linkState() {
        const on = new Set(), off = new Set();
        const state = { pose: linkPose(), language: SceneI18n.language, panel: panels.open, on: [], off: [] };
        if (vexag !== 1)
            state.vexag = vexag;
        for (const layer of linkLayers()) {
            const opened = openedLayers.get(layer.tag);
            if (layer.shown && opened === false)
                on.add(layer.tag);
            else if (!layer.shown && opened === true)
                off.add(layer.tag);
        }
        state.on = [...on];
        state.off = [...off];
        return state;
    }
    function placeCamera(pose) { camera.place({ target: displayed(pose.pivot[0], pose.pivot[1], pose.pivot[2]), yaw: pose.yaw, pitch: pose.pitch, distance: pose.distance, shift: pose.shift }); }
    // The view a link records, each layer switched through its own tick as a click would; what the
    // link leaves out (the exaggeration, a layer) is as the page opens.
    function applyLink(state) {
        applyingRestoredState = true;
        try {
            if (state.language && state.language !== SceneI18n.language)
                SceneI18n.set(state.language);
            const slide = (input, value) => { if (input && +input.value !== value) {
                input.value = String(value);
                input.dispatchEvent(new Event('input'));
            } };
            slide(document.getElementById('vex'), state.vexag ?? 1);
            const on = new Set(state.on), off = new Set(state.off);
            for (const layer of linkLayers()) {
                const want = on.has(layer.tag) ? true : off.has(layer.tag) ? false : openedLayers.get(layer.tag) ?? layer.shown;
                if (want === layer.shown)
                    continue;
                const tick = hud.querySelector(layer.tick);
                if (tick) {
                    tick.checked = want;
                    tick.dispatchEvent(new Event('change'));
                }
            }
            if (state.panel !== undefined)
                panels.show(state.panel);
        }
        finally {
            applyingRestoredState = false;
        }
        updateLegend();
        if (state.pose)
            placeCamera(state.pose);
    }
    const link = SceneLink.install({ read: linkState, apply: state => { applyLink(state); draw(); }, button: document.getElementById('copy-link'), copy: SceneToast.copy,
        notify: (text, copied) => toaster.show(text, copied ? 'tick-circle' : 'info-sign'), say });
    // A page reloaded after a lost graphics context restores its own controls; the link then gives
    // the camera as it last was.
    const linked = link.read();
    if (linked && restoredState) {
        if (linked.pose)
            placeCamera(linked.pose);
    }
    else if (linked)
        applyLink(linked);
    // Views open in this browser with Link views pressed follow one another's camera.
    const linkedViews = SceneLinkedViews.install({ button: document.getElementById('link-views'), crs: S.epsg, read: linkPose, apply: pose => { placeCamera(pose); draw(); }, toast: (message, icon) => toaster.show(message, icon) });
    linkChanged = () => { link.changed(); linkedViews.changed(); };
    started = true;
    // A lost context stops the drawing; once restored, the page is opened again with its controls,
    // camera and panel as they were.
    canvas.addEventListener('webglcontextlost', event => { event.preventDefault(); contextLost = true; (S.overlays || []).forEach((_, index) => releaseOverlay(index)); const warning = document.getElementById('warn'); warning.hidden = false; warning.textContent = say('The graphics context was lost. The view will recover when the device is available.'); });
    // Opens the page again with its controls, camera and panel as they are: after a lost context,
    // and when ``mining-pipeline site preview`` has drawn the page again with changed code.
    function reopen() {
        const controls = Array.from(hud.querySelectorAll('input,select')).map(control => ({ selector: tickSelector(control), value: control.value, checked: control.checked })).filter(item => item.selector);
        try {
            sessionStorage.setItem(restoreKey, JSON.stringify({ run_id: S.run_id, project: S.project, controls, cameraActions, panel: panels.open }));
        }
        catch { }
        window.location.reload();
    }
    // The shaders, textures and mesh buffers went with the context. A fresh document rebuilds them
    // and the event handlers from the unchanged shared payload.
    canvas.addEventListener('webglcontextrestored', reopen);
    window.addEventListener('resize', draw);
    draw();
    SceneLoading.ready();
})();
