// `npm run vendor`, after vendor_three_build.mjs: writes meshoptimizer's own encoder and decoder
// as the WebAssembly modules its JavaScript packages carry, for the Python side
// (src/mining_pipeline/core/spatial/meshopt.py), which encodes the 3-D view's surfaces with the
// encoder and reads them back with the decoder, while the page decodes them with the decoder's
// JavaScript from the same pinned package (tools/vendor_three.mjs). Each package unpacks its
// module and hands it to WebAssembly.instantiate as it loads; the bytes are taken there, so they
// are exactly the module meshoptimizer runs. The decoder is taken in its build without SIMD
// (WebAssembly.validate answers no while it loads), which every WebAssembly runtime runs. CI
// runs this and fails when the committed files differ.
import { writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const pkg = join(root, "node_modules", "meshoptimizer");
// Another folder may be given, as the tests do to build elsewhere.
const output = process.argv[2] ?? join(root, "src", "mining_pipeline", "core", "spatial");

async function captured(file) {
  const instantiate = WebAssembly.instantiate, validate = WebAssembly.validate;
  let bytes = null;
  WebAssembly.instantiate = (source, imports) => {
    bytes ??= new Uint8Array(source instanceof ArrayBuffer ? source : source.buffer).slice();
    return instantiate(source, imports);
  };
  WebAssembly.validate = () => false;
  try {
    const module = await import(pathToFileURL(join(pkg, file)).href);
    await Object.values(module)[0].ready;
  } finally {
    WebAssembly.instantiate = instantiate;
    WebAssembly.validate = validate;
  }
  if (!bytes) throw new Error(`${file} instantiated no WebAssembly module`);
  return bytes;
}

for (const [file, name] of [["meshopt_encoder.js", "meshopt_encoder.wasm"], ["meshopt_decoder.mjs", "meshopt_decoder.wasm"]]) {
  writeFileSync(join(output, name), await captured(file));
}
