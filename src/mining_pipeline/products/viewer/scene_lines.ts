// scene_lines.js is generated from scene_lines.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* Every line the 3-D view draws (the owner's "yes" of 8 December 2026 to redoing how lines are
   drawn): the licence boundary, the areas' outlines, the IP lines with their station ticks and
   survey arrows, every other outline on the ground (trend axes, trench axes and rims, candidate
   areas, contours), a drill hole's trace where its tube is thinner than a line, the frame's grid,
   floor and droppers, the slice's edges on the ground, an IP section's frame and the measured
   line. Before, an outline on the ground was a ribbon a fixed number of metres wide (a 1,200th
   of the view's span, 15 to 20 m at Nudengiin Khar), which read as a road close up and as a
   hairline far off, and the boundary, the frame and the measured line were WebGL lines one
   device pixel wide, which a print snapshot could not widen.

   A line here keeps one width on the screen at any distance: each segment is a quad laid on the
   screen round its two ends, as wide as the line and its casing, and the fragment shader keeps
   the pixels within the line's half width of the segment (a capsule, so joints and ends are
   round): its core in the line's colour and a casing round it in a dark tone (a light one round a
   dark line). The casing is drawn first for the whole line, so no segment's casing covers its
   neighbour's core. Widths are CSS pixels, drawn times the device's pixel ratio and times a
   snapshot's scale, so a print at four times the screen draws its lines four times as wide, as
   it draws everything else. Edges are smoothed by the canvas's multisampling (alpha to coverage).
   A line on the ground is laid on the ground's own triangles and pulled toward the eye by PULL of
   its half widths, so the relief beside it does not cut into it; where the ground or a body still
   hides it, it is drawn again dashed and faint (``hidden``) rather than left out. Lines are
   weighted by their place in the hierarchy (WEIGHTS).

   Dots and dashes keep their size on the screen and their place on the ground: their centres lie
   a whole power of two of metres apart along the line, the power that spaces them between a
   least spacing and twice that in pixels, every other one fading out as the camera draws back
   toward the next power (the areas' dotted outlines, the owner's choice of 24 November 2026), so
   they do not crawl along the line as the camera moves. Nothing here changes a value. */
const SceneLines = (() => {
    /** A line's core width and its casing on each side, in CSS pixels. */
    type Weight = {width: number; casing: number};
    // The hierarchy of lines, heaviest first (the drawing standard of the 3-D view: the licence
    // boundary over the areas over the survey lines over the tracks and routes, then the
    // contours): each heavier line is wider in its core and in its whole drawn width. ``frame`` is
    // the view's own grid, floor and droppers and an IP section's frame, hairlines.
    const WEIGHTS = {
        boundary: {width: 3.5, casing: 1.5},
        area: {width: 2.75, casing: 1.25},
        survey: {width: 2.25, casing: 1},
        track: {width: 1.75, casing: 0.75},
        contour: {width: 1.25, casing: 0.5},
        frame: {width: 1, casing: 0},
        // A band under a line over the stretch where it crosses something it tests (a trench
        // over its deposit body), as a hole's sleeve is wider than its trace; outside the order.
        sleeve: {width: 6, casing: 1},
    } satisfies Record<string, Weight>;
    const ORDER = ["boundary", "area", "survey", "track", "contour", "frame"] as const;
    // The dark casing round a light line (Blueprint's dark gray 1, #1c2127) and the light one
    // round a dark line, such as the areas' black dots (Blueprint's light gray 5, #f6f7f9). Not
    // Blueprint's black: that is the open feature's rim, kept for it alone
    // (color_ramps.RESERVED_SCENE_COLOURS).
    const DARK_CASING: Colour = [0.11, 0.129, 0.153], LIGHT_CASING: Colour = [0.965, 0.969, 0.976];
    /** The casing that reads round a line of ``colour``: light round a dark line, else dark. */
    const casingFor = (colour: Colour): Colour => 0.2126 * colour[0] + 0.7152 * colour[1] + 0.0722 * colour[2] < 0.25 ? LIGHT_CASING : DARK_CASING;
    // How far a line is pulled toward the eye, in its own drawn half widths at its distance: the
    // ground beside a line seen at a slant lies nearer the eye than the line within a few pixels.
    const PULL = 4;
    // A hidden stretch: dashes on 60 % of a period whose dashes are DASH_SPACING_PX to twice
    // that apart, at HIDDEN_ALPHA of the line's colour and HIDDEN_WIDTH of its core, uncased. A
    // dashed line (``dashed``, a planned line) is dashed the same way, whole and cased.
    const DASH_SPACING_PX = 10, HIDDEN_ALPHA = 0.55, HIDDEN_WIDTH = 0.8;
    // The round dots of a dotted line: DOT_PX across, centred DOT_SPACING_PX to twice that apart
    // (the areas' dots as the owner chose them on 24 November 2026).
    const DOT_PX = 3, DOT_SPACING_PX = 6;
    // three.js's GreaterDepth (6), which the vendored bundle does not name: a hidden stretch is
    // drawn only where something nearer the eye has been drawn over it.
    const GREATER_DEPTH = 6 as import("three").DepthModes;

    /** A line's points, scene-relative, in true metres (the engine stretches heights by the
        vertical exaggeration). */
    type Path = ArrayLike<number>[];
    /** A mark on a line: a tick across it at ``at``, ``length`` pixels long, an arrow pointing
        along it, ``length`` pixels from base to tip, or a square ``length`` pixels a side (a
        trench's pit); ``toward`` a point further along the line. */
    type Mark = {at: ArrayLike<number>; toward: ArrayLike<number>; kind: "tick" | "arrow" | "square"; length: number};

    // Per vertex: ``position`` this end of the segment (a mark's point), ``other`` its other end
    // (a point further along the line), and ``corner``: its side across the line (-1 or 1), its
    // end (-1 at the segment's start, 1 at its end; a mark's back and front), the metres along
    // the line at this end (a mark's length in pixels) and what it is (0 a segment, 1 a tick, 2
    // an arrow, 3 a square).
    function geometry(paths: Path[], marks: Mark[] = []) {
        let count = marks.length;
        for (const path of paths) count += Math.max(0, path.length - 1);
        const position = new Float32Array(count * 12), other = new Float32Array(count * 12), corner = new Float32Array(count * 16), index = new Uint32Array(count * 6);
        let k = 0;
        const put = (here: (end: number) => ArrayLike<number>, there: (end: number) => ArrayLike<number>, value: (end: number) => number, kind: number) => {
            for (let v = 0; v < 4; v++) {
                const end = v < 2 ? -1 : 1, side = v === 0 || v === 3 ? -1 : 1, p = here(end), q = there(end);
                position.set([p[0], p[1], p[2]], 12 * k + 3 * v); other.set([q[0], q[1], q[2]], 12 * k + 3 * v);
                corner.set([side, end, value(end), kind], 16 * k + 4 * v);
            }
            index.set([4 * k, 4 * k + 1, 4 * k + 2, 4 * k, 4 * k + 2, 4 * k + 3], 6 * k);
            k++;
        };
        for (const path of paths) {
            let along = 0;
            for (let i = 1; i < path.length; i++) {
                const a = path[i - 1], b = path[i], length = Math.hypot(b[0] - a[0], b[1] - a[1], b[2] - a[2]), from = along;
                if (length < 1e-9) continue;
                put(end => end < 0 ? a : b, end => end < 0 ? b : a, end => end < 0 ? from : from + length, 0);
                along += length;
            }
        }
        for (const mark of marks) put(() => mark.at, () => mark.toward, () => mark.length, {tick: 1, arrow: 2, square: 3}[mark.kind]);
        const made = new THREE.BufferGeometry();
        made.setAttribute("position", new THREE.BufferAttribute(position.slice(0, 12 * k), 3));
        made.setAttribute("other", new THREE.BufferAttribute(other.slice(0, 12 * k), 3));
        made.setAttribute("corner", new THREE.BufferAttribute(corner.slice(0, 16 * k), 4));
        made.setIndex(new THREE.BufferAttribute(index.slice(0, 6 * k), 1));
        made.computeBoundingSphere();
        return made;
    }

    // Both ends into view space; an end behind the near plane brought onto it along the segment
    // (both behind: nothing drawn); both pulled toward the eye by PULL half widths; then each
    // corner moved across the line and past its end on the screen. The varyings are written
    // times the corner's w and divided by it again in the fragment shader, which keeps them
    // linear on the screen as the corners are (GLSL ES has no noperspective). ``lineView``: the
    // canvas's device pixels across and up and the device pixels a CSS pixel takes (the
    // device's ratio times a snapshot's scale). ``lineSize``: half the core's width and the
    // casing's, in CSS pixels. ``lineAt`` holds the pixel's place across and along the segment
    // in CSS pixels from its start, w, and the segment's length on the screen.
    const VERTEX = `attribute vec3 other;attribute vec4 corner;uniform vec3 lineView;uniform vec2 lineSize;uniform float linePull;
varying vec4 lineAt;varying float lineMetres;varying float lineEye;varying float lineKind;
void main(){vec3 a=(modelViewMatrix*vec4(position,1.)).xyz,b=(modelViewMatrix*vec4(other,1.)).xyz;float near=projectionMatrix[3][2]/(projectionMatrix[2][2]-1.);
 lineKind=corner.w;lineMetres=corner.z;
 if(a.z>-near&&(b.z>-near||lineKind>.5)){gl_Position=vec4(2.,2.,2.,1.);lineAt=vec4(0.,0.,1.,0.);lineEye=1.;return;}
 if(a.z>-near)a=mix(a,b,(a.z+near*1.001)/(a.z-b.z));else if(b.z>-near)b=mix(b,a,(b.z+near*1.001)/(b.z-a.z));
 float px=lineView.z,pxm=2./(projectionMatrix[1][1]*lineView.y/px),hw=lineSize.x+lineSize.y+1.;
 float la=length(a),lb=length(b);a-=a/la*min(la*.5,linePull*hw*la*pxm);b-=b/lb*min(lb*.5,linePull*hw*lb*pxm);
 vec4 ca=projectionMatrix*vec4(a,1.),cb=projectionMatrix*vec4(b,1.);vec2 sa=ca.xy/ca.w*lineView.xy*.5,sb=cb.xy/cb.w*lineView.xy*.5;
 vec2 d=sb-sa;float len=length(d);d=len>1e-6?d/len:vec2(1.,0.);float side=corner.x,end=corner.y;
 if(lineKind<.5&&end>0.)d=-d;vec2 n=vec2(-d.y,d.x);vec2 at;vec2 offset;float span=0.;
 if(lineKind<.5){offset=n*side*hw+d*end*hw;at=vec2(side*hw,end<0.?-hw:len/px+hw);span=len/px;}
 else if(lineKind<1.5){float across=corner.z*.5+lineSize.y+1.;offset=n*side*across+d*end*hw;at=vec2(side*across,end*hw);}
 else{float l=corner.z*.5+lineSize.y+1.;offset=n*side*l+d*end*l;at=vec2(side*l,end*l);}
 lineEye=length(a);vec4 c=ca;c.xy+=offset*px/lineView.xy*2.*c.w;gl_Position=c;lineAt=vec4(at*c.w,c.w,span*c.w);}`;

    // How far the pixel lies outside the shape of the pass drawn (``linePass`` 0 the casing round
    // the core, 1 the core, 2 a hidden stretch, dashed and faint), in CSS pixels, smoothed over a
    // pixel at the edge: a segment's capsule, a tick's bar across the line (as thick as the line,
    // ``lineKind`` 1), an arrow's triangle pointing along it (2) or a square (3). ``lineStyle`` 1
    // dots the line, 2 dashes it;
    // ``lineDots`` holds the dots' size and least spacing in pixels and the metres a pixel spans a
    // metre from the eye; a dot is a square DOT_PX on a side, whole within it and smoothed over
    // the pixel outside, so it is DOT_PX dark pixels across wherever it falls on the pixel grid.
    // ``lineFar`` (metres, pixels) keeps a line only where that many metres a pixel's distance
    // away span fewer pixels than that on the screen: a trench's line, drawn far off where its
    // channel is too narrow to see and left out close up where the channel shows, as a hole's
    // line gives way to its tube.
    // three.js's clipping chunk, which the engine puts into every shader of its own, fades the
    // opacity it calls diffuseColor where a material smooths its edges by multisampling, as these
    // do, so the shader keeps one and draws with it.
    const FRAGMENT = `uniform vec3 lineColour;uniform vec3 lineCasing;uniform float lineAlpha;uniform vec2 lineSize;uniform int linePass;uniform int lineStyle;uniform vec3 lineDots;uniform vec2 lineFar;
varying vec4 lineAt;varying float lineMetres;varying float lineEye;varying float lineKind;
vec4 diffuseColor=vec4(1.);
float period(float spacing,out float level,out float top){float px=max(lineEye*lineDots.z,1e-6);level=log2(px*spacing);top=ceil(level);return exp2(top);}
void main(){if(lineFar.x>0.&&lineFar.x>=lineFar.y*lineEye*lineDots.z)discard;vec2 at=lineAt.xy/lineAt.z;float len=lineAt.w/lineAt.z,grow=linePass==0?lineSize.y:0.,core=linePass==2?lineSize.x*${HIDDEN_WIDTH.toFixed(2)}:lineSize.x,outside;
 if(lineKind<.5)outside=(at.y<0.?length(at):at.y>len?length(vec2(at.x,at.y-len)):abs(at.x))-core-grow;
 else if(lineKind<1.5)outside=max(abs(at.x)-lineMetres*.5,abs(at.y)-core)-grow;
 else if(lineKind<2.5){float l=lineMetres*.5,y=at.y/l;outside=max(-at.y-l,abs(at.x)-.6*l*(1.-y)*.5)-grow;}
 else outside=max(abs(at.x),abs(at.y))-lineMetres*.5-grow;
 float a=clamp(.5-outside,0.,1.);
 if(lineStyle==1&&lineKind<.5){float level,top,p=period(lineDots.y,level,top),k=floor(lineMetres/p+.5),px=max(lineEye*lineDots.z,1e-6);
  a=clamp(1.-(max(abs((lineMetres-k*p)/px),abs(at.x))-lineDots.x*.5-grow),0.,1.);if(mod(k,2.)>.5)a*=smoothstep(0.,.3,top-level);}
 if((linePass==2||lineStyle==2)&&lineKind<.5){float level,top,p=period(${DASH_SPACING_PX.toFixed(1)},level,top);if(fract(lineMetres/p)>.6)a=0.;}
 if(linePass==2)a*=${HIDDEN_ALPHA.toFixed(2)};
 a*=diffuseColor.a;if(a<=0.)discard;gl_FragColor=vec4(linePass==0?lineCasing:lineColour,a*lineAlpha);}`;

    /** How a set of lines is drawn: its colour, weight, casing colour (by its colour where not
        given), opacity, whether it is dotted or dashed, whether its hidden stretches are drawn dashed,
        whether it is drawn through whatever lies in front of it (the measured line), and how near
        it is left out (``far``: where ``metres`` span at least ``px`` pixels). */
    type Look = {colour: Colour; weight: Weight; casing?: Colour; alpha?: number; dotted?: boolean; dashed?: boolean; hidden?: boolean; always?: boolean; pull?: number; far?: {metres: number; px: number}};
    type Uniform = {value: unknown};
    /** The uniforms every line shares, set once a frame (``frame``). */
    const shared = {lineView: {value: [1, 1, 1]}, lineDots: {value: [DOT_PX, DOT_SPACING_PX, 0]}};
    /** Set once a frame: the canvas's device pixels, the device pixels a CSS pixel takes (times a
        snapshot's scale), and the metres a CSS pixel of the screen spans a metre from the eye. */
    function frame(width: number, height: number, density: number, pxm: number) {
        shared.lineView.value = [width, height, density];
        shared.lineDots.value = [DOT_PX, DOT_SPACING_PX, pxm];
    }
    /** The materials of one set of lines, in the order they are drawn: its casing (where it has
        one), its core and, where asked, its hidden stretches; ``make`` builds a shader material
        as the engine builds every other, the slice's clipping included. */
    function materials(look: Look, make: (vertex: string, fragment: string, own: Record<string, Uniform>, settings: Record<string, unknown>) => InstanceType<typeof THREE.ShaderMaterial>) {
        const own = (pass: number) => ({
            ...shared, lineColour: {value: look.colour}, lineCasing: {value: look.casing ?? casingFor(look.colour)}, lineAlpha: {value: look.alpha ?? 1},
            lineSize: {value: [look.weight.width / 2, look.weight.casing]}, linePass: {value: pass}, lineStyle: {value: look.dotted ? 1 : look.dashed ? 2 : 0}, linePull: {value: look.pull ?? PULL},
            lineFar: {value: look.far ? [look.far.metres, look.far.px] : [0, 0]},
        });
        const opaque = (look.alpha ?? 1) >= 1 && !look.always;
        const drawn = {...(opaque ? {alphaToCoverage: true} : {transparent: true}), ...(look.always ? {depthTest: false, depthWrite: false} : {})};
        const made: InstanceType<typeof THREE.ShaderMaterial>[] = [];
        // A casing writes no depth, so every line's core, drawn after every casing (the engine
        // orders the passes), lies over the casing of a line beside or across it.
        if (look.weight.casing > 0) made.push(make(VERTEX, FRAGMENT, own(0), {...drawn, depthWrite: false}));
        made.push(make(VERTEX, FRAGMENT, own(1), drawn));
        if (look.hidden && !look.always) made.push(make(VERTEX, FRAGMENT, own(2), {transparent: true, depthWrite: false, depthFunc: GREATER_DEPTH}));
        return made;
    }
    /** The half width a set of lines is drawn at on the screen, in CSS pixels, which picks it. */
    const reach = (weight: Weight) => weight.width / 2 + weight.casing;
    /** The weight a layer of outlines on the ground is drawn at, by what its lines are: the
        areas' outlines, the survey lines (the IP lines, flight or walking lines), contours (a
        layer drawn narrower, ``line_width`` below a half), else tracks, routes, axes and every
        other outline. */
    function weightOf(overlay: {label_role?: string | undefined; line_width?: number | undefined; role?: unknown}): Weight {
        if (overlay.label_role === "area") return WEIGHTS.area;
        if (overlay.label_role === "line" || overlay.role === "survey") return WEIGHTS.survey;
        if ((overlay.line_width ?? 1) < 0.5) return WEIGHTS.contour;
        return WEIGHTS.track;
    }
    /** Which stations of a line carry their number: one at each whole ``step`` of metres of
        chainage, the station nearest it within a quarter step, ``step`` the least of 100, 200,
        500, 1,000 metres and so on that keeps the numbers at least ``apart`` pixels apart where
        a metre of the line spans ``pxPerMetre`` pixels. ``stations`` are the chainages. */
    function stationNumbers(stations: number[], pxPerMetre: number, apart = 56) {
        const steps = [100, 200, 500, 1000, 2000, 5000, 10000];
        const step = steps.find(s => s * pxPerMetre >= apart) ?? steps[steps.length - 1];
        const chosen = new Map<number, number>();
        stations.forEach((station, i) => {
            const whole = Math.round(station / step) * step, off = Math.abs(station - whole);
            if (off > step / 4) return;
            const held = chosen.get(whole);
            if (held === undefined || off < Math.abs(stations[held] - whole)) chosen.set(whole, i);
        });
        return {step, indices: [...chosen.values()].sort((a, b) => a - b)};
    }
    return {WEIGHTS, ORDER, DARK_CASING, LIGHT_CASING, DOT_PX, DOT_SPACING_PX, PULL, HIDDEN_ALPHA, VERTEX, FRAGMENT,
        casingFor, geometry, frame, materials, reach, weightOf, stationNumbers};
})();
