// The parts of three.js and three-mesh-bvh that the 3-D view's three.js engine
// (src/mining_pipeline/products/viewer/scene_three.ts) uses, and nothing else. `npm run vendor`
// bundles this file with the pinned esbuild into one classic script that defines the global
// THREE (src/mining_pipeline/products/viewer/vendor_three.js), which the page inlines before the
// viewer's own scripts. vendor_three.d.ts types that global with the same names, and
// tests/test_viewer_vendor.py holds the lists equal.
export {
  AdditiveBlending,
  BufferAttribute,
  BufferGeometry,
  DoubleSide,
  EqualStencilFunc,
  Group,
  Line,
  LinearFilter,
  LinearMipmapLinearFilter,
  LinearSRGBColorSpace,
  Matrix4,
  Mesh,
  NearestFilter,
  NotEqualStencilFunc,
  PerspectiveCamera,
  Raycaster,
  ReplaceStencilOp,
  Scene,
  ShaderMaterial,
  Texture,
  Vector2,
  WebGLRenderer,
} from "three";
export { acceleratedRaycast, computeBoundsTree, disposeBoundsTree } from "three-mesh-bvh";
