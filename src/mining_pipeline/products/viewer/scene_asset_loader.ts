// scene_asset_loader.js is generated from scene_asset_loader.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";

window.SceneAssets = (() => {
    type Descriptor = {url: string; sha256: string; payload_sha256: string};
    type Entry = {
        reference: Descriptor; kind: string; script: HTMLScriptElement; received: boolean; settled: boolean;
        promise: Promise<unknown>; finish: (error: unknown, value?: unknown) => void; timeout: ReturnType<typeof setTimeout>;
    };
    const pending = new Map<string, Entry>(), scripts = new WeakMap<object, Entry>();
    const kinds = new Set(["raster_image", "vector_rings"]);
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
        const url = new URL(reference.path, document.baseURI);
        if (url.protocol !== "file:" || (url.hostname && url.hostname !== "localhost") ||
            url.search || url.hash || !url.pathname.toLowerCase().endsWith(".js")) {
            throw new Error("Scene asset URL must identify a local script file");
        }
        return {url: url.href, sha256: reference.sha256, payload_sha256: reference.payload_sha256};
    }

    function validateShape(value: unknown, kind: string) {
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
        if (!globalThis.crypto?.subtle) {
            return Promise.reject(new Error("Scene asset SHA-256 verification requires a secure local context"));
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
        Promise.resolve().then(() => crypto.subtle.digest("SHA-256", bytes)).then(digest => {
            if (entry.settled) return;
            const actualHash = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
            if (actualHash !== payloadHash) throw new Error("Scene asset payload SHA-256 hash mismatch");
            entry.finish(null, validateShape(JSON.parse(jsonText), entry.kind));
        }).catch(error => entry.finish(error));
    }

    async function orderedParts(parts: Descriptor[]) {
        const records: OverlayRing[] = [];
        for (const part of parts) {
            const verified = await request(part, "vector_rings") as OverlayRing[];
            for (const record of verified) records.push(record);
        }
        return records;
    }

    function load<T extends SceneAssetPayload = SceneAssetPayload>(value: SceneAssetPayload | SceneAssetReference): Promise<T> {
        if (typeof value === "string" || Array.isArray(value)) return Promise.resolve(value) as Promise<T>;
        try {
            const reference = value?.scene_asset;
            if (!reference || !kinds.has(reference.kind)) throw new Error("Unknown scene asset kind");
            if (Object.hasOwn(reference, "parts")) {
                if (reference.kind !== "vector_rings" || !Array.isArray(reference.parts) || !reference.parts.length ||
                    ["path", "sha256", "payload_sha256"].some(key => Object.hasOwn(reference, key))) {
                    throw new Error("Scene vector rings multipart declaration has an invalid shape");
                }
                return orderedParts(reference.parts.map(descriptor)) as Promise<T>;
            }
            return request(descriptor(reference as SceneAssetFile), reference.kind) as Promise<T>;
        } catch (error) {
            return Promise.reject(error);
        }
    }

    return Object.freeze({load, receive});
})();
