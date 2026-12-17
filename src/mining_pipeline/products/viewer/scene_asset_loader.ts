// scene_asset_loader.js is generated from scene_asset_loader.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";

window.SceneAssets = (() => {
    type Descriptor = {url: string; sha256: string; payload_sha256: string};
    type Entry = {
        reference: Descriptor; kind: string; script: HTMLScriptElement; received: boolean; settled: boolean;
        promise: Promise<unknown>; finish: (error: unknown, value?: unknown) => void; timeout: ReturnType<typeof setTimeout>;
    };
    const pending = new Map<string, Entry>(), scripts = new WeakMap<object, Entry>();
    const kinds = new Set(["raster_image", "vector_rings", "layer_geometry", "model_cells", "point_cloud"]);
    // The kinds a list held in several files may be (scene_transport.MULTIPART_KINDS).
    const multipart = new Set(["vector_rings", "point_cloud"]);
    // The record fields a layer's geometry asset may hold (scene_transport.GEOMETRY_FIELDS): a
    // textured mesh's vertices, triangles and texture coordinates. A body carries its cells
    // (cell_mask) on its record; one that opens hidden keeps the points and triangles of each
    // part of its surface between their centres in a file (scene_transport.NESTED_GEOMETRY_FIELDS),
    // the rest of each part on its record.
    const geometryFields = new Set(["vertices", "faces", "uv"]);
    const surfaceParts = new Set(["surface.inside", "surface.beyond"]);
    const base64Pattern = /^[A-Za-z0-9+/]*={0,2}$/;
    const hashPattern = /^[0-9a-f]{64}$/;
    const maximumPayloadBytes = 16 * 1024 * 1024;

    function descriptor(reference: SceneAssetFile): Descriptor {
        if (!reference || typeof reference !== "object" || Array.isArray(reference)) {
            throw new Error("Scene asset script declaration is missing");
        }
        if (!hashPattern.test(reference.sha256) || !hashPattern.test(reference.payload_sha256)) {
            throw new Error("Scene asset declaration requires SHA-256 hashes");
        }
        if (typeof reference.path !== "string" || !reference.path) {
            throw new Error("Scene asset requires a local script path");
        }
        const page = new URL(document.baseURI);
        const url = new URL(reference.path, page);
        // An asset script is one of the page's own files: on this machine when the page was
        // opened from disk, and from the same server when a web server sent the page.
        const beside = url.protocol === "file:"
            ? page.protocol === "file:" && (!url.hostname || url.hostname === "localhost")
            : (url.protocol === "https:" || url.protocol === "http:") && url.origin === page.origin;
        if (!beside || url.search || url.hash || !url.pathname.toLowerCase().endsWith(".js")) {
            throw new Error("Scene asset URL must identify a script file beside the page");
        }
        return {url: url.href, sha256: reference.sha256, payload_sha256: reference.payload_sha256};
    }

    // Browsers give crypto.subtle only to secure pages (opened from disk, over HTTPS or from
    // localhost), so a page a web server sends over plain HTTP checks its assets with this
    // SHA-256 of its own (FIPS 180-4).
    const roundConstants = new Uint32Array([
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
        0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
        0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
        0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
        0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
        0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
    ]);

    function rotate(value: number, bits: number) {
        return (value >>> bits) | (value << (32 - bits));
    }

    function sha256(bytes: Uint8Array) {
        const state = new Uint32Array([
            0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
        ]);
        const padded = new Uint8Array(Math.ceil((bytes.length + 9) / 64) * 64);
        padded.set(bytes);
        padded[bytes.length] = 0x80;
        const view = new DataView(padded.buffer);
        view.setUint32(padded.length - 8, Math.floor(bytes.length / 0x20000000));
        view.setUint32(padded.length - 4, (bytes.length % 0x20000000) * 8);
        const words = new Uint32Array(64);
        for (let block = 0; block < padded.length; block += 64) {
            for (let i = 0; i < 16; i++) words[i] = view.getUint32(block + 4 * i);
            for (let i = 16; i < 64; i++) {
                const early = words[i - 15], late = words[i - 2];
                words[i] = words[i - 16] + (rotate(early, 7) ^ rotate(early, 18) ^ (early >>> 3)) +
                    words[i - 7] + (rotate(late, 17) ^ rotate(late, 19) ^ (late >>> 10));
            }
            let [a, b, c, d, e, f, g, h] = state;
            for (let i = 0; i < 64; i++) {
                const first = (h + (rotate(e, 6) ^ rotate(e, 11) ^ rotate(e, 25)) + ((e & f) ^ (~e & g)) +
                    roundConstants[i] + words[i]) | 0;
                const second = ((rotate(a, 2) ^ rotate(a, 13) ^ rotate(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) | 0;
                h = g; g = f; f = e; e = (d + first) | 0; d = c; c = b; b = a; a = (first + second) | 0;
            }
            state[0] += a; state[1] += b; state[2] += c; state[3] += d;
            state[4] += e; state[5] += f; state[6] += g; state[7] += h;
        }
        return Array.from(state, word => word.toString(16).padStart(8, "0")).join("");
    }

    function digest(bytes: Uint8Array<ArrayBuffer>): Promise<string> {
        const subtle = globalThis.crypto?.subtle;
        if (!subtle) return Promise.resolve().then(() => sha256(bytes));
        return Promise.resolve().then(() => subtle.digest("SHA-256", bytes)).then(hash =>
            Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, "0")).join(""));
    }

    const encoded = (item: unknown) => typeof item === "string" && base64Pattern.test(item);
    // A surface part's arrays: its points and triangles alone, in that order.
    const surfaceArrays = (item: unknown) => !!item && typeof item === "object" && !Array.isArray(item) &&
        Object.keys(item).join() === "vertices,faces" && Object.values(item).every(encoded);
    function validGeometry(value: unknown) {
        if (!value || typeof value !== "object" || Array.isArray(value)) return false;
        const entries = Object.entries(value);
        return entries.length > 0 && entries.every(([key, item]) => geometryFields.has(key) ? encoded(item) : surfaceParts.has(key) && surfaceArrays(item));
    }

    // A 3-D model's cells (scene_transport.MODEL_CELL_FIELDS): the octree's frame, and its codes
    // and each cell's value and flags as base64 text, with its DOI index where it records one.
    const modelFields = ["encoding", "origin", "finest_m", "roots", "depth", "count", "tree", "values", "flags"];
    function validModelCells(value: unknown) {
        if (!value || typeof value !== "object" || Array.isArray(value)) return false;
        const cells = value as Record<string, unknown>, whole = (item: unknown) => Number.isInteger(item) && (item as number) >= 0;
        const doi = Object.hasOwn(cells, "doi");
        return Object.keys(cells).length === modelFields.length + (doi ? 1 : 0) && modelFields.every(field => Object.hasOwn(cells, field)) &&
            (!doi || typeof cells.doi === "string" && base64Pattern.test(cells.doi)) &&
            cells.encoding === "octree_cells" &&
            Array.isArray(cells.origin) && cells.origin.length === 3 && cells.origin.every(item => typeof item === "number" && Number.isFinite(item)) &&
            typeof cells.finest_m === "number" && cells.finest_m > 0 &&
            Array.isArray(cells.roots) && cells.roots.length === 3 && cells.roots.every(item => whole(item) && item > 0) &&
            whole(cells.depth) && whole(cells.count) &&
            ["tree", "values", "flags"].every(field => typeof cells[field] === "string" && base64Pattern.test(cells[field] as string));
    }

    // A part of a point cloud (scene_transport.POINT_CLOUD_FIELDS): its count of points and its
    // positions and colours as base64 text.
    function validCloudPart(value: unknown) {
        if (!value || typeof value !== "object" || Array.isArray(value)) return false;
        const part = value as Record<string, unknown>;
        return Object.keys(part).join() === "count,positions,colours" && Number.isInteger(part.count) && (part.count as number) > 0 &&
            encoded(part.positions) && encoded(part.colours);
    }

    function validateShape(value: unknown, kind: string) {
        if (kind === "point_cloud") {
            if (!validCloudPart(value)) throw new Error("Scene point cloud payload has an invalid shape");
            return value;
        }
        if (kind === "model_cells") {
            if (!validModelCells(value)) throw new Error("Scene model cells payload has an invalid shape");
            return value;
        }
        if (kind === "layer_geometry") {
            if (!validGeometry(value)) throw new Error("Scene layer geometry payload has an invalid shape");
            return value;
        }
        if (kind === "raster_image") {
            if (typeof value !== "string" || !/^data:image\/[a-z0-9.+-]+;base64,[A-Za-z0-9+/]+={0,2}$/.test(value)) {
                throw new Error("Scene raster image payload must be an embedded image with a valid shape");
            }
            return value;
        }
        if (!Array.isArray(value) || (value as OverlayRing[]).some(record => !record || typeof record !== "object" ||
            Array.isArray(record) || !Array.isArray(record.pts) || record.pts.some(point =>
                !Array.isArray(point) || point.length < 2 || point.some(coordinate =>
                    typeof coordinate !== "number" || !Number.isFinite(coordinate))))) {
            throw new Error("Scene vector rings payload has an invalid shape");
        }
        return value;
    }

    function request(reference: Descriptor, kind: string) {
        const existing = pending.get(reference.payload_sha256);
        if (existing) {
            if (existing.kind !== kind || existing.reference.url !== reference.url ||
                existing.reference.sha256 !== reference.sha256) {
                return Promise.reject(new Error("Concurrent scene asset hash declarations conflict"));
            }
            return existing.promise;
        }
        const script = document.createElement("script");
        const entry = {reference, kind, script, received: false, settled: false} as Entry;
        entry.promise = new Promise((resolve, reject) => {
            entry.finish = (error, value) => {
                if (entry.settled) return;
                entry.settled = true;
                clearTimeout(entry.timeout);
                pending.delete(reference.payload_sha256);
                scripts.delete(script);
                script.onload = null;
                script.onerror = null;
                script.remove();
                if (error) reject(error); else resolve(value);
            };
        });
        script.src = reference.url;
        script.async = true;
        script.onload = () => {
            if (!entry.received) entry.finish(new Error("Scene asset script did not provide its declared callback"));
        };
        script.onerror = () => entry.finish(new Error("Could not load scene asset script"));
        entry.timeout = setTimeout(() => entry.finish(new Error("Scene asset request timed out")), 30000);
        pending.set(reference.payload_sha256, entry);
        scripts.set(script, entry);
        try {
            document.head.appendChild(script);
        } catch (error) {
            entry.finish(error);
        }
        return entry.promise;
    }

    function receive(payloadHash: unknown, jsonText: unknown) {
        const entry = scripts.get(document.currentScript as HTMLScriptElement);
        if (!entry) throw new Error("Unexpected scene asset callback source");
        if (payloadHash !== entry.reference.payload_sha256 || pending.get(payloadHash as string) !== entry) {
            entry.finish(new Error("Unexpected scene asset callback hash"));
            return;
        }
        if (entry.received) {
            entry.finish(new Error("Duplicate scene asset callback"));
            return;
        }
        entry.received = true;
        if (typeof jsonText !== "string" || jsonText.length > maximumPayloadBytes) {
            entry.finish(new Error("Scene asset JSON payload exceeds its bounded size or is not text"));
            return;
        }
        const bytes = new TextEncoder().encode(jsonText);
        if (bytes.byteLength > maximumPayloadBytes) {
            entry.finish(new Error("Scene asset JSON payload exceeds its bounded UTF-8 size"));
            return;
        }
        // The script transport cannot expose its bytes without file-origin fetch permissions.
        // The publisher verifies the script hash; this boundary verifies the exact JSON text.
        digest(bytes).then(actualHash => {
            if (entry.settled) return;
            if (actualHash !== payloadHash) throw new Error("Scene asset payload SHA-256 hash mismatch");
            entry.finish(null, validateShape(JSON.parse(jsonText), entry.kind));
        }).catch(error => entry.finish(error));
    }

    // A list kept in several files, read one file after another and joined in their order: an
    // outline layer's rings, each file a run of them, or a point cloud's parts, each file one.
    async function orderedParts(parts: Descriptor[], kind: string) {
        const records: unknown[] = [];
        for (const part of parts) {
            const verified = await request(part, kind);
            if (kind !== "vector_rings") { records.push(verified); continue; }
            for (const record of verified as OverlayRing[]) records.push(record);
        }
        return records;
    }

    function load<T extends SceneAssetPayload = SceneAssetPayload>(value: string | OverlayRing[] | SceneCloudPart[] | SceneAssetReference): Promise<T> {
        if (typeof value === "string" || Array.isArray(value)) return Promise.resolve(value) as Promise<T>;
        try {
            const reference = value?.scene_asset;
            if (!reference || !kinds.has(reference.kind)) throw new Error("Unknown scene asset kind");
            if (Object.hasOwn(reference, "parts")) {
                if (!multipart.has(reference.kind) || !Array.isArray(reference.parts) || !reference.parts.length ||
                    ["path", "sha256", "payload_sha256"].some(key => Object.hasOwn(reference, key))) {
                    throw new Error("Scene multipart declaration has an invalid shape");
                }
                return orderedParts(reference.parts.map(descriptor), reference.kind) as Promise<T>;
            }
            // A cloud of one part is a list of one, as the scene restores it.
            if (reference.kind === "point_cloud") return request(descriptor(reference as SceneAssetFile), reference.kind).then(part => [part]) as Promise<T>;
            if (reference.kind === "layer_geometry") {
                // The reference names the record fields its file holds; the file must hold
                // exactly those, so a layer is never drawn from another layer's geometry.
                const fields = reference.fields;
                if (!Array.isArray(fields) || !fields.length || new Set(fields).size !== fields.length ||
                    fields.some(field => !geometryFields.has(field) && !surfaceParts.has(field))) {
                    throw new Error("Scene layer geometry declaration must name the fields it holds");
                }
                return request(descriptor(reference as SceneAssetFile), reference.kind).then(value => {
                    const held = Object.keys(value as object);
                    if (held.length !== fields.length || held.some(field => !fields.includes(field))) {
                        throw new Error("Scene layer geometry payload differs from its declared fields");
                    }
                    return value;
                }) as Promise<T>;
            }
            return request(descriptor(reference as SceneAssetFile), reference.kind) as Promise<T>;
        } catch (error) {
            return Promise.reject(error);
        }
    }

    /** The bytes a base64 text holds. */
    function bytes(text: string) { const raw = atob(text), out = new Uint8Array(raw.length); for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i); return out; }
    /** The bytes a base64 text of deflated data (RFC 1950, as Python's zlib writes it) holds,
        inflated by the browser's own zlib (DecompressionStream). */
    async function inflate(text: string) {
        if (typeof DecompressionStream === "undefined") throw new Error("This browser cannot inflate the view's data");
        const stream = new Blob([bytes(text)]).stream().pipeThrough(new DecompressionStream("deflate"));
        return new Uint8Array(await new Response(stream).arrayBuffer());
    }

    return Object.freeze({load, receive, bytes, inflate});
})();
