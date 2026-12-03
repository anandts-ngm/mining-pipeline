// scene_probe.js is generated from scene_probe.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* What is drawn under the pointer, for the status bar: which layer is nearest the eye at the
   pointer's pixel, and what a ground image holds in the cell under it.

   The layer is found as the depth pass finds the point (SceneTools.depthPicker): the same meshes
   in the same order, drawn with the same depth test and slice, each in a colour of its own, so
   the layer read is the one whose surface the point lies on. A ground image of a quantity carries
   its cells' values (scene_values.value_grid): the cell holding the point gives its own value. A
   surface drawn from its values (scene_value_drape.ts) is read as it is drawn, the value
   interpolated between the cell centres around the point by the shader's rule, and with it the
   value of the cell holding the point, the number every product quotes; where the shader draws
   nothing, nothing is read. A class image is read by its pixel's colour, which keys one
   class of its legend. A picture, a colour composite, a section and a sample layer hold only
   colours on the page, so they are named for what they are. */
const SceneProbe = (() => {
    const VS = `attribute vec3 p;uniform mat4 mvp;uniform float vex;varying vec3 wp;void main(){wp=p;gl_Position=mvp*vec4(p.x,p.y,p.z*vex,1.0);}`;
    const FS = `#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
uniform vec3 id;varying vec3 wp;${SceneTools.CLIP_GLSL}
void main(){if(clipped(wp))discard;gl_FragColor=vec4(id,1.0);}`;
    // The step that marks a cell without a value (scene_values.NO_VALUE).
    const NO_VALUE = 65535;

    /** Which of the meshes ``view.meshes()`` lists is drawn nearest the eye at a pixel. */
    function layerPicker(gl: WebGLRenderingContext) {
        function shader(type: number, source: string) { const s = gl.createShader(type)!; gl.shaderSource(s, source); gl.compileShader(s); return s; }
        const program = gl.createProgram()!;
        gl.attachShader(program, shader(gl.VERTEX_SHADER, VS)); gl.attachShader(program, shader(gl.FRAGMENT_SHADER, FS)); gl.linkProgram(program);
        const at = {p: gl.getAttribLocation(program, "p"), mvp: gl.getUniformLocation(program, "mvp"), vex: gl.getUniformLocation(program, "vex"), id: gl.getUniformLocation(program, "id"), clip: SceneTools.clipLocations(gl, program)};
        const framebuffer = gl.createFramebuffer(), texture = gl.createTexture(), depth = gl.createRenderbuffer();
        let size = "", revision = -1;
        function render(view: PickView) {
            const {width, height} = gl.canvas, requested = `${width}:${height}`;
            gl.bindFramebuffer(gl.FRAMEBUFFER, framebuffer);
            if (size !== requested) {
                gl.bindTexture(gl.TEXTURE_2D, texture);
                gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
                gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
                gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
                gl.bindRenderbuffer(gl.RENDERBUFFER, depth); gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT16, width, height);
                gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, depth);
                size = requested; revision = -1;
            }
            if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) return false;
            if (revision === view.revision) return true;
            gl.viewport(0, 0, width, height); gl.useProgram(program);
            gl.disable(gl.BLEND); gl.disable(gl.DITHER); gl.enable(gl.DEPTH_TEST); gl.depthMask(true); gl.depthFunc(gl.LESS);
            gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
            for (let i = 0; i < gl.getParameter(gl.MAX_VERTEX_ATTRIBS); i++) gl.disableVertexAttribArray(i);
            gl.uniformMatrix4fv(at.mvp, false, view.mvp); gl.uniform1f(at.vex, view.vexag); SceneTools.applyClip(gl, at.clip, view.clip);
            view.meshes().forEach((mesh, index) => {
                if (!mesh || !mesh.count) return;
                const id = index + 1;
                gl.uniform3f(at.id, (id & 255) / 255, ((id >> 8) & 255) / 255, ((id >> 16) & 255) / 255);
                gl.bindBuffer(gl.ARRAY_BUFFER, mesh.vb); gl.enableVertexAttribArray(at.p); gl.vertexAttribPointer(at.p, 3, gl.FLOAT, false, 0, 0);
                if (mesh.ib) { gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, mesh.ib); gl.drawElements(mesh.mode ?? gl.TRIANGLES, mesh.count, mesh.type ?? gl.UNSIGNED_SHORT, 0); }
                else if (mesh.tri) gl.drawArrays(gl.TRIANGLES, 0, mesh.count);
            });
            revision = view.revision;
            return true;
        }
        /** The index in ``view.meshes()`` of the mesh drawn at a client pixel, or -1 where none is. */
        function pick(view: PickView, clientX: number, clientY: number): number {
            const rect = (gl.canvas as HTMLCanvasElement).getBoundingClientRect();
            if (clientX < rect.left || clientY < rect.top || clientX >= rect.right || clientY >= rect.bottom) return -1;
            const previous = gl.getParameter(gl.CURRENT_PROGRAM);
            try {
                if (!render(view)) return -1;
                const x = Math.floor((clientX - rect.left) * gl.canvas.width / rect.width), y = gl.canvas.height - 1 - Math.floor((clientY - rect.top) * gl.canvas.height / rect.height);
                const pixel = new Uint8Array(4); gl.readPixels(x, y, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
                return pixel[0] + pixel[1] * 256 + pixel[2] * 65536 - 1;
            } finally { gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.useProgram(previous); gl.enable(gl.DITHER); }
        }
        return {pick};
    }

    type ValueCells = {width: number; height: number; offset: number; step: number; unit: string; steps: Uint16Array; space: string};
    function bytes(text: string) { const raw = atob(text), out = new Uint8Array(raw.length); for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i); return out; }
    /** A value grid's steps, inflated by the browser's own zlib (DecompressionStream). */
    async function inflate(grid: SceneValueGrid): Promise<ValueCells> {
        if (typeof DecompressionStream === "undefined") throw new Error("This browser cannot inflate the values");
        const stream = new Blob([bytes(grid.data)]).stream().pipeThrough(new DecompressionStream("deflate"));
        const buffer = await new Response(stream).arrayBuffer();
        if (buffer.byteLength !== grid.width * grid.height * 2) throw new Error("A value grid holds one value for each of its cells");
        // The steps are little-endian, as every browser's typed arrays are.
        return {width: grid.width, height: grid.height, offset: grid.offset, step: grid.step, unit: grid.unit, steps: new Uint16Array(buffer), space: grid.space ?? "linear"};
    }
    /** The value a step stands for: on a grid cut in log10, ten to the power of the step's. */
    function stepValue(cells: ValueCells, step: number) {
        const value = cells.offset + step * cells.step;
        return cells.space === "log10" ? 10 ** value : value;
    }
    /** How finely the grid resolves ``value``: its step, or on a grid cut in log10 the change one
        step makes at that value. */
    function resolution(cells: ValueCells, value: number) {
        return cells.space === "log10" ? Math.abs(value) * cells.step * Math.LN10 : cells.step;
    }
    /** The pixel of an image ``width`` by ``height`` over ``extent`` (west, south, east, north;
        north row first) that holds a point, or null for a point beyond it. */
    function cellOf(extent: Extent, width: number, height: number, east: number, north: number): [number, number] | null {
        const [w, s, e, n] = extent;
        if (!(east >= w && east <= e && north >= s && north <= n) || !(e > w) || !(n > s)) return null;
        return [Math.min(width - 1, Math.floor((east - w) / (e - w) * width)), Math.min(height - 1, Math.floor((n - north) / (n - s) * height))];
    }
    /** The value of the cell holding a point, or null where the cell has none. */
    function cellValue(cells: ValueCells, extent: Extent, east: number, north: number): number | null {
        const cell = cellOf(extent, cells.width, cells.height, east, north);
        if (!cell) return null;
        const step = cells.steps[cell[1] * cells.width + cell[0]];
        return step === NO_VALUE ? null : stepValue(cells, step);
    }
    /** A value to the decimals its step resolves, at most three, with its thousands grouped. */
    function formatValue(value: number, step: number) {
        const decimals = step > 0 ? Math.max(0, Math.min(3, Math.ceil(-Math.log10(step)) - 1)) : 3;
        return value.toLocaleString("en-US", {minimumFractionDigits: decimals, maximumFractionDigits: decimals});
    }
    function hexRgb(hex: string) { return [1, 3, 5].map(k => parseInt(hex.slice(k, k + 2), 16)); }
    /** The class of a class image whose colour and opacity lie nearest the pixel's (two classes
        may share a colour at different opacities), or null for a clear pixel. */
    function classOf(pixel: ArrayLike<number>, classes: {colour?: string; opacity?: number | null; label?: string}[]) {
        if (pixel[3] === 0) return null;
        let best: string | null = null, distance = Infinity;
        for (const item of classes) {
            if (!/^#[0-9a-f]{6}$/i.test(item.colour || "")) continue;
            const rgb = hexRgb(item.colour!), alpha = Math.round(255 * (item.opacity ?? 1));
            const d = (rgb[0] - pixel[0]) ** 2 + (rgb[1] - pixel[1]) ** 2 + (rgb[2] - pixel[2]) ** 2 + (alpha - pixel[3]) ** 2;
            if (d < distance) { distance = d; best = item.label ?? null; }
        }
        return best;
    }

    /** A reading of a quantity; ``cell`` is the value of the cell holding the point where the
        value read is the one drawn between the cell centres. */
    type Reading = {kind: "value"; value: string; unit: string; cell?: string} | {kind: "class"; label: string} | {kind: "none" | "outside" | "image" | "loading" | "error"};
    /** What the ground image ``index`` of ``surfaces`` holds at a point: its cell's value, its
        class, none, or only colours. An image's values (or, for a class image, its picture) are
        read the first time the pointer comes over it and kept while it stays the image read;
        ``ready`` is told once they are in. */
    function drapeReader(surfaces: SceneSurface[], ready: () => void) {
        type Held = {index: number; cells?: ValueCells; picture?: {image: HTMLImageElement; context: CanvasRenderingContext2D}; failed?: boolean};
        let held: Held | null = null;
        const isClasses = (surface: SceneSurface) => surface.classes === true || surface.legend?.kind === "classes";
        function prepare(index: number): Held {
            if (held?.index === index) return held;
            const own: Held = {index}, surface = surfaces[index];
            held = own;
            const done = () => { if (held === own) ready(); }, failed = () => { own.failed = true; done(); };
            if (surface.values) {
                const source = "scene_asset" in surface.values ? SceneAssets.load<SceneValueGrid>(surface.values) : Promise.resolve(surface.values);
                source.then(inflate).then(cells => { own.cells = cells; done(); }).catch(failed);
            } else if (surface.image) {
                SceneAssets.load<string>(surface.image).then(uri => { const image = new Image(); image.src = uri; return image.decode().then(() => image); }).then(image => {
                    // The picture is read one pixel at a time, each copied whole onto a canvas of
                    // one pixel, so no second copy of a large map is made.
                    const canvas = document.createElement("canvas"); canvas.width = 1; canvas.height = 1;
                    const context = canvas.getContext("2d", {willReadFrequently: true});
                    if (!context) throw new Error("No canvas to read the picture on");
                    context.imageSmoothingEnabled = false; own.picture = {image, context}; done();
                }).catch(failed);
            }
            return own;
        }
        function read(index: number, east: number, north: number): Reading {
            const surface = surfaces[index];
            if (!surface) return {kind: "outside"};
            const pixels = surface.pixels;
            if (!cellOf(surface.extent, pixels?.[0] ?? 1, pixels?.[1] ?? 1, east, north)) return {kind: "outside"};
            if (!surface.values && !isClasses(surface)) return {kind: "image"};
            const own = prepare(index);
            if (own.failed) return {kind: "error"};
            if (own.cells) {
                const cells = own.cells, value = cellValue(cells, surface.extent, east, north);
                if (surface.value_drape) {
                    const drawn = SceneValueDrape.between(cells, surface.extent, east, north);
                    if (drawn === null) return {kind: "none"};
                    return {kind: "value", value: formatValue(drawn, resolution(cells, drawn)), unit: cells.unit,
                        ...(value === null ? {} : {cell: formatValue(value, resolution(cells, value))})};
                }
                return value === null ? {kind: "none"} : {kind: "value", value: formatValue(value, resolution(cells, value)), unit: cells.unit};
            }
            if (own.picture) {
                const {image, context} = own.picture, cell = cellOf(surface.extent, image.naturalWidth, image.naturalHeight, east, north);
                if (!cell) return {kind: "outside"};
                context.clearRect(0, 0, 1, 1); context.drawImage(image, cell[0], cell[1], 1, 1, 0, 0, 1, 1);
                const label = classOf(context.getImageData(0, 0, 1, 1).data, surface.legend?.classes || []);
                return label === null ? {kind: "none"} : {kind: "class", label};
            }
            return {kind: "loading"};
        }
        /** Lets go of the values or picture held. */
        function release() { held = null; }
        return {read, release};
    }
    return {layerPicker, drapeReader, cellOf, cellValue, formatValue, classOf, inflate, stepValue};
})();
