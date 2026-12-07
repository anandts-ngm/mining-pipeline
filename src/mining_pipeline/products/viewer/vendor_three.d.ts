/* The global THREE that vendor_three.js defines: the names tools/vendor_three.mjs exports from
   three, three-mesh-bvh and meshoptimizer, typed by @types/three and the others' own types at the
   versions package.json pins. tests/test_viewer_vendor.py holds this list, the entry's and the built
   global's names equal, so a name used here is one the page has. */
type VendorThreeNames =
    | "AdditiveBlending" | "BufferAttribute" | "BufferGeometry" | "CustomBlending" | "DataTexture" | "DepthStencilFormat"
    | "DepthTexture" | "DirectionalLight" | "DoubleSide" | "EqualStencilFunc" | "FrontSide" | "Group" | "HalfFloatType"
    | "HemisphereLight" | "Line" | "LineSegments" | "LinearFilter" | "LinearMipmapLinearFilter"
    | "LinearSRGBColorSpace" | "Matrix4" | "Mesh" | "MeshLambertMaterial" | "NearestFilter" | "NoBlending" | "NotEqualStencilFunc"
    | "OneFactor" | "OneMinusSrcAlphaFactor" | "PerspectiveCamera" | "Plane" | "RGFormat" | "RawShaderMaterial" | "Raycaster"
    | "ReplaceStencilOp" | "Scene" | "ShaderMaterial" | "Texture" | "UnsignedInt248Type" | "Vector2"
    | "WebGLRenderTarget" | "WebGLRenderer" | "ZeroFactor";
type VendorBvhNames = "acceleratedRaycast" | "computeBoundsTree" | "disposeBoundsTree";
type VendorMeshoptNames = "MeshoptDecoder";
declare const THREE: Pick<typeof import("three"), VendorThreeNames> & Pick<typeof import("three-mesh-bvh"), VendorBvhNames>
    & Pick<typeof import("meshoptimizer/decoder"), VendorMeshoptNames>;
