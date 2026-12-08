// scene_value_drape.js is generated from scene_value_drape.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* A continuous grid drawn from its values: the magnetic grids, the zonation's surfaces and the
   deposit maps' continuous maps (products/scene_value_drape.py, the owner's report of 3 December
   2026 that they read as pictures).

   The page holds such a surface as its cells' values (the 16-bit steps of
   scene_values.value_grid, which the status bar reads too), its palette as a table of 256 colours
   and its colour stretch, and the levels its sheets contour it at. The shader (``SHADER``) takes the
   value at each screen pixel between the four cell centres around it, by the rule the sheets draw
   with (between_centres.fine): bilinear weights over the centres that hold a value, the centre
   diagonally across from the nearest counted only where one of the two beside it holds one. Only
   then is the value coloured, through the palette's table, so every colour drawn is the palette's
   and a cell centre is drawn in its cell's own colour (colour mapping after interpolation:
   Schroeder, Martin and Lorensen 2006, The Visualization Toolkit, chapter 6; Moreland 2009 on the
   colours interpolation in red, green and blue makes). The values are read with nearest sampling
   and interpolated in the shader, since the graphics card cannot filter a value packed into two
   bytes. The surface ends where the cells' validity, interpolated alike, falls to one half, half
   way between a mapped and an unmapped centre, so its edge runs across the corners of the cell
   staircase.

   The contours are drawn where the interpolated value crosses each level, only within the mapped
   centres (on the triangle of three where the fourth is unmapped, as contourpy contours a sheet):
   a pixel's distance from a level is the value's distance from it over the value's change across
   one pixel (its screen-space derivatives), so every line is the same
   width on the screen at any zoom, anti-aliased over one pixel (Gustavson 2012, Procedural
   Textures in GLSL, OpenGL Insights, chapter 7). A line closer than a few pixels to the next of
   its kind fades out, so a grid seen from far reads as its colours, not as a mesh of lines. A
   dashed line is dashed along whichever of east or north it runs nearer to, in steps of a power
   of two metres near the dash's length on the screen, so its dashes stay put as the view turns.

   Far off, where a screen pixel spans more than one cell, the surface is drawn from a picture of
   its cells the page colours itself from the values and averages over mipmap levels, as every
   ground image is, since one value read per pixel would pick one cell in several and shimmer; the
   contours fade out there too. A grid larger than the device's textures is drawn from that
   picture close up as well, magnified linearly between the cells' centres, without contours; the
   contours' outline layers remain for it.

   ``create`` keeps what the page knows of each surface it draws (its stretch, its levels, whether
   its contours are switched off) and gives the shader's settings, the legend's words and the
   contours' switch; scene_three puts the surface on the graphics card from its preparation
   (``prepare``) and sets the shader's uniforms from the settings. */
const SceneValueDrape = (() => {
    // The step that marks a cell without a value (scene_values.NO_VALUE).
    const NO_VALUE = 65535;
    // The most levels a surface is contoured at (scene_value_drape.MOST_LEVELS): the length of the
    // shader's array of levels, which GLSL needs before any surface is read, so it is written here
    // and tests/test_scene_value_drape.py holds it equal to Python's, as it holds RAMP_SIZE.
    const MOST_LEVELS = 32;
    // The colours of a palette's table (scene_value_drape.RAMP_SIZE).
    const RAMP_SIZE = 256;
    // How the contours are drawn, in CSS pixels: a contour, a heavier one (an index contour, a
    // sheet's strongest level), the dark or white edge either side of a line drawn over one, and a
    // dash's period with the share of it drawn. Presentation, after the sheets' 0.35 and 0.75 pt
    // lines and their (3, 2) dashes.
    const LINE_PX = 1.0, HEAVIER_PX = 1.9, HALO_PX = 0.75, DASH_PX = 8, DASH_ON = 0.6;

    type Cells = SceneValueCells;

    /** The value ``step`` stands for in a grid's own unit. */
    function valueOf(cells: Cells, step: number) {
        const value = cells.offset + step * cells.step;
        return cells.space === "log10" ? 10 ** value : value;
    }

    /** The step drawn at a point of ``extent`` (west, south, east, north): interpolated between
        the four cell centres around it as the shader does, or null where nothing is drawn. */
    function stepAt(cells: Cells, extent: Extent, east: number, north: number): number | null {
        const [w, s, e, n] = extent;
        if (!(east >= w && east <= e && north >= s && north <= n) || !(e > w) || !(n > s)) return null;
        const x = (east - w) / (e - w) * cells.width - 0.5, y = (n - north) / (n - s) * cells.height - 0.5;
        const i = Math.floor(x), j = Math.floor(y), fx = x - i, fy = y - j;
        const at = (c: number, r: number) => cells.steps[Math.min(cells.height - 1, Math.max(0, r)) * cells.width + Math.min(cells.width - 1, Math.max(0, c))];
        const q = [at(i, j), at(i + 1, j), at(i, j + 1), at(i + 1, j + 1)];
        const held = q.map(step => step === NO_VALUE ? 0 : 1);
        const cover = (held[0] * (1 - fx) + held[1] * fx) * (1 - fy) + (held[2] * (1 - fx) + held[3] * fx) * fy;
        if (cover < 0.5) return null;
        const counted = held.slice();
        if (fx >= 0.5 && fy >= 0.5) counted[0] *= Math.max(held[1], held[2]);
        else if (fx >= 0.5) counted[2] *= Math.max(held[0], held[3]);
        else if (fy >= 0.5) counted[1] *= Math.max(held[0], held[3]);
        else counted[3] *= Math.max(held[1], held[2]);
        const weights = [(1 - fx) * (1 - fy), fx * (1 - fy), (1 - fx) * fy, fx * fy].map((weight, k) => weight * counted[k]);
        const total = weights.reduce((sum, weight) => sum + weight, 0);
        return total > 0 ? weights.reduce((sum, weight, k) => sum + weight * q[k], 0) / total : null;
    }

    /** The value drawn at a point, in the grid's own unit, or null where nothing is drawn. */
    function between(cells: Cells, extent: Extent, east: number, north: number): number | null {
        const step = stepAt(cells, extent, east, north);
        return step === null ? null : valueOf(cells, step);
    }

    /** The shader's uniforms and ``valueDrape(far, uv, w)``: the colour of a surface drawn from its
        values at ``uv`` (its image's coordinates, north row first) over ``far``, the colour its
        averaged picture gives there, with ``w`` the point on the ground in metres from the view's
        origin. Its values' low byte is read from the red channel of their texture and the high
        from the green, as scene_three lays them. */
    const SHADER = `uniform int vdOn;uniform sampler2D vdValues;uniform sampler2D vdRamp;uniform vec4 vdSize;uniform vec2 vdStretch;uniform vec4 vdLevels[${MOST_LEVELS}];uniform float vdCount;uniform vec4 vdWidths;uniform vec3 vdColour;uniform vec3 vdHeavier;uniform vec4 vdHalo;uniform vec4 vdDash;
float vdStep(vec2 c){vec4 t=texture2D(vdValues,(clamp(c,vec2(0.),vdSize.xy-1.)+.5)*vdSize.zw);return floor(t.g*255.+.5)*256.+floor(t.r*255.+.5);}
float vdHeld(float q){return 1.-step(${NO_VALUE - 0.5},q);}
vec3 vdRampAt(float q){return texture2D(vdRamp,vec2((clamp(vdStretch.x+vdStretch.y*q,0.,1.)*${RAMP_SIZE - 1}.+.5)/${RAMP_SIZE}.,.5)).rgb;}
vec4 valueDrape(vec4 far,vec2 uv,vec3 w){
 vec2 p=uv*vdSize.xy-.5,i=floor(p),f=p-i;
 float q00=vdStep(i),q10=vdStep(i+vec2(1.,0.)),q01=vdStep(i+vec2(0.,1.)),q11=vdStep(i+vec2(1.,1.));
 float v00=vdHeld(q00),v10=vdHeld(q10),v01=vdHeld(q01),v11=vdHeld(q11);
 float cover=mix(mix(v00,v10,f.x),mix(v01,v11,f.x),f.y);
 float a00=v00,a10=v10,a01=v01,a11=v11;
 if(f.x>=.5&&f.y>=.5)a00*=max(v10,v01);else if(f.x>=.5)a01*=max(v00,v11);else if(f.y>=.5)a10*=max(v00,v11);else a11*=max(v10,v01);
 vec4 k=vec4((1.-f.x)*(1.-f.y)*a00,f.x*(1.-f.y)*a10,(1.-f.x)*f.y*a01,f.x*f.y*a11);
 float total=k.x+k.y+k.z+k.w,q=total>0.?dot(k,vec4(q00,q10,q01,q11))/total:0.;
 float texels=max(length(dFdx(p)),length(dFdy(p))),g=max(length(vec2(dFdx(q),dFdy(q))),1e-6),metres=max(length(dFdx(w.xy)),length(dFdy(w.xy)));
 float n=v00+v10+v01+v11;vec2 gap=vec2(2.-v10-v11,2.-v01-v11);
 float hull=n>3.5?1.:n>2.5?step(1.,abs(f.x-gap.x)+abs(f.y-gap.y)):0.;
 float east=mix(q10-q00,q11-q01,f.y)/vdDash.z,north=mix(q01-q00,q11-q10,f.x)/vdDash.w;
 float period=exp2(floor(log2(max(vdDash.x*metres,1e-3))+.5));
 float dash=step(fract((abs(north)>abs(east)?w.x:w.y)/period),vdDash.y);
 float line=0.,edge=0.,level=0.,heavy=0.;
 for(int j=0;j<${MOST_LEVELS};j++){if(float(j)>=vdCount)break;vec4 L=vdLevels[j];
  float h=mod(L.y,2.),shown=mix(1.,dash,step(1.5,L.y))*smoothstep(3.,6.,L.z/g),d=abs(q-L.x)/g,width=mix(vdWidths.x,vdWidths.y,h);
  float c=clamp(.5*width+.5-d,0.,1.)*shown;edge=max(edge,clamp(.5*width+vdWidths.z+.5-d,0.,1.)*shown);
  if(c>line){line=c;level=L.x;heavy=h;}}
 vec3 scaled=vdRampAt(level),near=vdRampAt(q);
 vec3 stroke=mix(mix(vdColour,vdHeavier,heavy),scaled,step(.5,vdWidths.w));
 float close=1.-smoothstep(1.,2.,texels),drawn=hull*(1.-smoothstep(3.,6.,texels));
 vec4 c=vec4(mix(far.rgb,near,close),mix(far.a,cover,close));
 c.rgb=mix(c.rgb,vdHalo.rgb,edge*drawn*vdHalo.a);c.rgb=mix(c.rgb,stroke,line*drawn);
 if(uv.x<0.||uv.x>1.||uv.y<0.||uv.y>1.)return far;
 return c;}
`;

    /** What the page keeps of a surface it draws: whether it is drawn from its values (``values``;
        else from its picture alone), its grid's size, stretch and levels, its drape and the size
        of one of its cells in metres. */
    type Held = {
        values: boolean; width: number; height: number;
        stretch: [number, number]; levels: Float32Array; count: number; drape: SceneValueDrape; cell: [number, number];
    };
    /** A surface made ready for the graphics card (``prepare``): its picture far off, its values
        two bytes a cell, low byte first (null where it is drawn from its picture alone), and its
        palette's table, three bytes a colour. */
    type Prepared = {picture: ReturnType<typeof picture>; steps: Uint8Array | null; ramp: Uint8Array};
    /** The settings of the shader for a surface (``settings``), its uniforms' values by name less
        the ``vd``. */
    type Settings = {
        size: [number, number, number, number]; stretch: [number, number]; levels: Float32Array; count: number;
        widths: [number, number, number, number]; colour: Colour; heavier: Colour; halo: [number, number, number, number]; dash: [number, number, number, number];
    };
    type Options = {
        /** Draws the view again. */
        draw: () => void;
        /** Builds the legend again. */
        refresh: () => void;
        /** The ground image list (its controls' suffix) image ``index`` is listed in. */
        listOf: (index: number) => string;
        /** The ground image shown, or -1. */
        shown: () => number;
    };

    /** The bytes a base64 text holds. */
    function bytes(text: string) { const raw = atob(text), out = new Uint8Array(raw.length); for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i); return out; }
    /** The bytes a base64 text of deflated data (RFC 1950, as Python's zlib writes it) holds,
        inflated by the browser's own zlib (DecompressionStream). */
    async function inflate(text: string) {
        if (typeof DecompressionStream === "undefined") throw new Error("This browser cannot inflate the values");
        const stream = new Blob([bytes(text)]).stream().pipeThrough(new DecompressionStream("deflate"));
        return new Uint8Array(await new Response(stream).arrayBuffer());
    }
    const escape = SceneI18n.escapeHTML, say = SceneI18n.t, format = SceneI18n.format;
    const number = (value: number) => Number(value.toPrecision(4)).toLocaleString("en-US", {maximumFractionDigits: 6});

    /** The stretch's position of a step: ``t = a + b × step``, from 0 at the stretch's least value to
        1 at its greatest, in the space the steps are cut in. */
    function stretchOf(cells: Cells, drape: SceneValueDrape): [number, number] {
        const log = cells.space === "log10";
        const low = log ? Math.log10(drape.minimum) : drape.minimum, high = log ? Math.log10(drape.maximum) : drape.maximum;
        return [(cells.offset - low) / (high - low), cells.step / (high - low)];
    }

    /** The levels as the shader reads them, four numbers each: the level as a step of the values,
        whether it is heavier (1) and dashed (2) added, and the steps to the nearest level of its own
        weight (a heavier line fades only when the heavier lines crowd), with how many there are. */
    function levelsOf(cells: Cells, drape: SceneValueDrape): [Float32Array, number] {
        const out = new Float32Array(MOST_LEVELS * 4), contours = drape.contours;
        if (!contours || !(cells.step > 0)) return [out, 0];
        const log = cells.space === "log10";
        const levels = contours.levels.map(level => ((log ? Math.log10(level) : level) - cells.offset) / cells.step);
        const count = Math.min(MOST_LEVELS, levels.length);
        for (let k = 0; k < count; k++) {
            const heavier = contours.heavier[k] === true;
            const dashed = contours.dashed || (contours.dashed_below != null && contours.levels[k] < contours.dashed_below);
            let spacing = 1e9;
            for (let other = 0; other < count; other++) if (other !== k && (!heavier || contours.heavier[other])) spacing = Math.min(spacing, Math.abs(levels[other] - levels[k]));
            out.set([levels[k], (heavier ? 1 : 0) + (dashed ? 2 : 0), spacing, 0], k * 4);
        }
        return [out, count];
    }

    /** The picture of a surface's cells far off: each cell's value coloured through the palette's
        table as the shader colours it, clear where it has none, colours multiplied by their
        opacity, at most ``largest`` pixels a side (every ``stride``-th cell where the grid is
        larger). */
    function picture(cells: Cells, ramp: Uint8Array, stretch: [number, number], largest: number) {
        const stride = Math.max(1, Math.ceil(Math.max(cells.width, cells.height) / largest));
        const w = Math.ceil(cells.width / stride), h = Math.ceil(cells.height / stride);
        const out = new Uint8Array(w * h * 4);
        for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
            const step = cells.steps[y * stride * cells.width + x * stride], at = (y * w + x) * 4;
            if (step === NO_VALUE) continue;
            const t = Math.min(1, Math.max(0, stretch[0] + stretch[1] * step)) * (RAMP_SIZE - 1), low = Math.floor(t), high = Math.min(RAMP_SIZE - 1, low + 1), share = t - low;
            for (let channel = 0; channel < 3; channel++) out[at + channel] = Math.round(ramp[low * 3 + channel] * (1 - share) + ramp[high * 3 + channel] * share);
            out[at + 3] = 255;
        }
        return {pixels: out, w, h, stride};
    }

    /** What the page knows of the surfaces it draws from their values: each one's stretch and
        levels once it is prepared, the shader's settings for it, and the contours' words, switch
        and outline layer. */
    function create(options: Options) {
        const built = new Map<number, Held>(), hidden = new Set<number>();

        /** Whether the page draws ground image ``record`` from its values. */
        function drawn(record: SceneSurface | undefined) { return !!record?.value_drape && !!record.values; }

        /** The image's values, inflated. */
        function load(record: SceneSurface): Promise<Cells> {
            const values = record.values!;
            const source = "scene_asset" in values ? SceneAssets.load<SceneValueGrid>(values) : Promise.resolve(values);
            return source.then(SceneProbe.inflate);
        }

        /** Makes image ``index`` ready for a device whose textures are at most ``largest`` texels a
            side: its picture far off, and its values and palette's table where the grid fits the
            device, so a grid larger than the device takes is drawn from its picture alone. The
            values go as they are, two bytes a cell, low byte first, to be read by nearest texel, so
            no step is blended before the shader takes it. */
        function prepare(index: number, record: SceneSurface, cells: Cells, largest: number): Prepared {
            const drape = record.value_drape!, ramp = bytes(drape.ramp), stretch = stretchOf(cells, drape);
            if (ramp.length !== RAMP_SIZE * 3) throw new Error("A palette's table holds 256 colours");
            const values = cells.width <= largest && cells.height <= largest;
            const [levels, count] = levelsOf(cells, drape), extent = record.extent;
            built.set(index, {values, width: cells.width, height: cells.height, stretch, levels, count, drape,
                cell: [(extent[2] - extent[0]) / cells.width, (extent[3] - extent[1]) / cells.height]});
            return {picture: picture(cells, ramp, stretch, largest), steps: values ? new Uint8Array(cells.steps.buffer, cells.steps.byteOffset, cells.steps.byteLength) : null, ramp};
        }

        /** Forgets image ``index``; the engine lets go of its textures. */
        function release(index: number) { built.delete(index); }

        /** Whether image ``index`` is drawn from its values with its contours shown. */
        function contoured(index: number) { const held = built.get(index); return !!held?.values && held.count > 0 && !hidden.has(index); }

        /** The shader's settings for image ``index`` at ``density`` device pixels a CSS pixel, or
            null where it is not drawn from its values (``vdOn`` 0). */
        function settings(index: number, density: number): Settings | null {
            const held = index >= 0 ? built.get(index) : undefined;
            if (!held?.values) return null;
            const contours = held.drape.contours, colour = contours?.colour ?? [0, 0, 0], halo = contours?.halo;
            return {
                size: [held.width, held.height, 1 / held.width, 1 / held.height], stretch: held.stretch, levels: held.levels,
                count: hidden.has(index) ? 0 : held.count,
                widths: [LINE_PX * density, HEAVIER_PX * density, halo ? HALO_PX * density : 0, contours?.colouring === "scale" ? 1 : 0],
                colour, heavier: contours?.heavier_colour ?? colour, halo: [halo?.[0] ?? 0, halo?.[1] ?? 0, halo?.[2] ?? 0, halo ? 1 : 0],
                dash: [DASH_PX * density, DASH_ON, held.cell[0], held.cell[1]],
            };
        }

        /** Whether outline layer ``overlay`` is the contours the shader draws on image ``index``, so
            the page leaves its ribbons undrawn while that image is the ground. */
        function covers(overlay: SceneOverlay | undefined, index: number) {
            const key = index >= 0 ? built.get(index)?.drape.key : undefined;
            return !!key && overlay?.contours_of === key && contoured(index);
        }

        /** What the legend says of the contours drawn on image ``index``. */
        function words(index: number) {
            const contours = built.get(index)?.drape.contours;
            if (!contours || !contoured(index)) return "";
            const unit = contours.unit || "";
            const parts = contours.interval != null && contours.heavier_interval != null
                ? [format("Contours every {0}, every {1} heavier", number(contours.interval) + unit, number(contours.heavier_interval) + unit)]
                : [format("Contours at {0}", contours.levels.map(number).join(", "))];
            if (contours.outer_interval != null && contours.outer_interval !== contours.heavier_interval) parts.push(format("beyond the colour stretch every {0}", number(contours.outer_interval) + unit));
            if (contours.dashed) parts.push(say("dashed"));
            else if (contours.dashed_below != null && contours.levels.some(level => level < contours.dashed_below!)) parts.push(format("dashed below {0}", number(contours.dashed_below) + unit));
            return parts.join("; ");
        }

        /** Adds the contours' words to the ground image's legend ``panel``, and brings the
            contours' switch of each list to the image shown. */
        function legend(panel: HTMLElement, index: number) {
            const text = words(index);
            if (text) { const row = document.createElement("div"); row.className = "contour-words"; row.textContent = text; panel.append(row); }
            sync();
        }

        /** The switch of the contours drawn on the ground image of list ``list``, shown while that
            image has contours the page draws. */
        function controls(list: string) {
            return `<div class="row" data-contours-row="${escape(list)}" hidden><label><input type="checkbox" data-contours="${escape(list)}" checked> ${escape(say("Contours on the ground image"))}</label></div>`;
        }

        let host: HTMLElement | null = null;
        function sync() {
            if (!host) return;
            const index = options.shown(), list = index >= 0 ? options.listOf(index) : null, held = index >= 0 ? built.get(index) : undefined;
            const available = !!held?.values && held.count > 0;
            host.querySelectorAll<HTMLElement>("[data-contours-row]").forEach(row => { row.hidden = !available || row.dataset.contoursRow !== list; });
            host.querySelectorAll<HTMLInputElement>("input[data-contours]").forEach(box => { box.checked = !hidden.has(index); });
        }

        /** Listens to the contours' switches in ``hud``. */
        function wire(hud: HTMLElement) {
            host = hud;
            hud.querySelectorAll<HTMLInputElement>("input[data-contours]").forEach(box => box.addEventListener("change", () => {
                const index = options.shown();
                if (index < 0) return;
                if (box.checked) hidden.delete(index); else hidden.add(index);
                options.refresh(); options.draw();
            }));
            sync();
        }

        return {drawn, load, prepare, release, settings, covers, contoured, legend, controls, wire, sync};
    }

    return {SHADER, create, between, valueOf, stepAt, bytes, inflate, RAMP_SIZE, MOST_LEVELS, NO_VALUE};
})();
