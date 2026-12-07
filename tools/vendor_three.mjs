// The parts of three.js and three-mesh-bvh that the 3-D view's three.js engine
// (src/mining_pipeline/products/viewer/scene_three.ts) uses, and nothing else, and
// meshoptimizer's decoder, which reads the page's surfaces (scene_page.ts). `npm run vendor`
// bundles this file with the pinned esbuild into one classic script that defines the global
// THREE (src/mining_pipeline/products/viewer/vendor_three.js), which the page inlines before the
// viewer's own scripts. vendor_three.d.ts types that global with the same names, and
// tests/test_viewer_vendor.py holds the lists equal.
export {
  AdditiveBlending,
  BufferAttribute,
  BufferGeometry,
  CustomBlending,
  DataTexture,
  DepthStencilFormat,
  DepthTexture,
  DirectionalLight,
  DoubleSide,
  EqualStencilFunc,
  FrontSide,
  Group,
  HalfFloatType,
  HemisphereLight,
  Line,
  LineSegments,
  LinearFilter,
  LinearMipmapLinearFilter,
  LinearSRGBColorSpace,
  Matrix4,
  Mesh,
  MeshLambertMaterial,
  NearestFilter,
  NoBlending,
  NotEqualStencilFunc,
  OneFactor,
  OneMinusSrcAlphaFactor,
  PerspectiveCamera,
  Plane,
  RGFormat,
  RawShaderMaterial,
  Raycaster,
  ReplaceStencilOp,
  Scene,
  ShaderMaterial,
  Texture,
  UnsignedInt248Type,
  Vector2,
  WebGLRenderTarget,
  WebGLRenderer,
  ZeroFactor,
} from "three";
export { acceleratedRaycast, computeBoundsTree, disposeBoundsTree } from "three-mesh-bvh";
export { MeshoptDecoder } from "meshoptimizer/decoder";
