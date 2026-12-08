// scene_probe.js is generated from scene_probe.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* What a ground image holds under the pointer, for the status bar (the layer drawn there is
   scene_three's pick). A ground image of a quantity carries
   its cells' values (scene_values.value_grid): the cell holding the point gives its own value. A
   surface drawn from its values (scene_value_drape.ts) is read as it is drawn, the value
   interpolated between the cell centres around the point by the shader's rule, and with it the
   value of the cell holding the point, the number every product quotes; where the shader draws
   nothing, nothing is read. A class image is read by its pixel's colour, which keys one
   class of its legend. A picture, a colour composite, a section and a sample layer hold only
   colours on the page, so they are named for what they are. */
const SceneProbe = (() => {
    /** A value grid's steps, inflated by the browser's own zlib (DecompressionStream). */
    async function inflate(grid: SceneValueGrid): Promise<SceneValueCells> {
        if (typeof DecompressionStream === "undefined") throw new Error("This browser cannot inflate the values");
        const stream = new Blob([SceneValueDrape.bytes(grid.data)]).stream().pipeThrough(new DecompressionStream("deflate"));
        const buffer = await new Response(stream).arrayBuffer();
        if (buffer.byteLength !== grid.width * grid.height * 2) throw new Error("A value grid holds one value for each of its cells");
        // The steps are little-endian, as every browser's typed arrays are.
        return {width: grid.width, height: grid.height, offset: grid.offset, step: grid.step, unit: grid.unit, steps: new Uint16Array(buffer), space: grid.space ?? "linear"};
    }
    /** How finely the grid resolves ``value``: its step, or on a grid cut in log10 the change one
        step makes at that value. */
    function resolution(cells: SceneValueCells, value: number) {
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
    function cellValue(cells: SceneValueCells, extent: Extent, east: number, north: number): number | null {
        const cell = cellOf(extent, cells.width, cells.height, east, north);
        if (!cell) return null;
        const step = cells.steps[cell[1] * cells.width + cell[0]];
        return step === SceneValueDrape.NO_VALUE ? null : SceneValueDrape.valueOf(cells, step);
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

    /** A reading of a quantity, ``value`` written to the decimals its grid resolves and
        ``number`` as read; ``cell`` is the value of the cell holding the point where the
        value read is the one drawn between the cell centres. */
    type Reading = {kind: "value"; value: string; number: number; unit: string; cell?: string} | {kind: "class"; label: string} | {kind: "none" | "outside" | "image" | "loading" | "error"};
    /** What the ground image ``index`` of ``surfaces`` holds at a point: its cell's value, its
        class, none, or only colours. An image's values (or, for a class image, its picture) are
        read the first time the pointer comes over it and kept while it stays the image read;
        ``ready`` is told once they are in. */
    function drapeReader(surfaces: SceneSurface[], ready: () => void) {
        type Held = {index: number; cells?: SceneValueCells; picture?: {image: HTMLImageElement; context: CanvasRenderingContext2D}; failed?: boolean};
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
                    return {kind: "value", value: formatValue(drawn, resolution(cells, drawn)), number: drawn, unit: cells.unit,
                        ...(value === null ? {} : {cell: formatValue(value, resolution(cells, value))})};
                }
                return value === null ? {kind: "none"} : {kind: "value", value: formatValue(value, resolution(cells, value)), number: value, unit: cells.unit};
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
    return {drapeReader, cellOf, cellValue, formatValue, classOf, inflate};
})();
