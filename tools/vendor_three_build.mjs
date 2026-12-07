// `npm run vendor`: bundles tools/vendor_three.mjs with the pinned esbuild into
// src/mining_pipeline/products/viewer/vendor_three.js, one minified classic script that defines
// the global THREE. esbuild prints the same bytes on every platform, and CI runs this and fails
// when the committed file differs, so the file is only ever this build of the pinned packages.
import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const esbuild = require("esbuild");
const root = dirname(dirname(fileURLToPath(import.meta.url)));
const version = (name) =>
  JSON.parse(readFileSync(join(root, "node_modules", name, "package.json"), "utf8")).version;
// Another entry and output may be given, in that order, as the tests do to build elsewhere.
const [entry, output] = process.argv.length > 2
  ? process.argv.slice(2, 4)
  : [join(root, "tools", "vendor_three.mjs"), join(root, "src", "mining_pipeline", "products", "viewer", "vendor_three.js")];

const result = await esbuild.build({
  entryPoints: [entry],
  bundle: true,
  format: "iife",
  globalName: "THREE",
  minify: true,
  target: "es2022",
  platform: "browser",
  charset: "ascii",
  legalComments: "none",
  write: false,
  logLevel: "warning",
});
const code = result.outputFiles[0].text;
// The page inlines the script in an HTML script element (products/scene_browser.py), which the
// HTML parser ends at the first "</script" in any case and which "<!--" can keep from ending at
// all. esbuild escapes "</script" in strings, and no "<!--" is in this build of the pinned
// packages. A later version that brings one is refused here, for a person to look at, rather
// than rewritten into text that might no longer mean what it did.
for (const marker of ["</script", "<!--"]) {
  if (code.toLowerCase().includes(marker)) {
    throw new Error(`the vendored build holds ${marker}, which would cut the page it is inlined in`);
  }
}
const header =
  `// vendor_three.js is generated from tools/vendor_three.mjs by \`npm run vendor\`: three ` +
  `${version("three")}, three-mesh-bvh ${version("three-mesh-bvh")}, meshoptimizer ` +
  `${version("meshoptimizer")}, bundled by esbuild ${version("esbuild")}. Never edit it.\n`;
writeFileSync(output, header + code, "utf8");
