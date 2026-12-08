// scene_occlusion.js is generated from scene_occlusion.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* Ambient occlusion on the solid bodies, worked out from their depth once the solid bodies are
   drawn and before anything else is (scene_three): a fold, a hollow or the foot of one body
   against another is darkened by how much of the sky the solids around it hide. It is what gives
   a matte surface its shape without a highlight, as ParaView's and Leapfrog Geo's solids are
   drawn. Everything here is presentation: it changes how dark a pixel of a solid is, never where a
   surface is or which colour it carries, and a face open to the sky (no solid within the
   occlusion's reach in front of it) keeps its colour exactly, so a face lit head-on still shows
   its legend colour (tests/test_scene_lighting.py).

   The occlusion reads a depth of its own, of the solids drawn again at half resolution, and not
   the frame's: each body is drawn a few steps of the depth buffer back by its rank, so that
   coincident faces of nested shells show in a fixed order (scene_three behind), and a step scaled
   by each triangle's slope differs from triangle to triangle of one surface, which the occlusion
   would read as folds and darken in blotches. The upsampling weighs by the depth of the pixel
   drawn, which those steps do not move by more than they allow.

   The method is Scalable Ambient Obscurance (McGuire, Mara and Luebke, HPG 2012), the estimator
   of the Alchemy algorithm (McGuire et al., HPG 2011) taken on a spiral of taps about each pixel,
   turned by a different angle at every pixel so that the few taps of neighbouring pixels cover the
   disc between them, then smoothed by a separable blur that keeps to one surface (a bilateral
   filter on depth), as SAO does. It is computed at half the frame's resolution, the cost growing
   with the pixels drawn, and brought back to every pixel by joint bilateral upsampling (Kopf et
   al., SIGGRAPH 2007): the four nearest half-resolution values, each weighed by how near its depth
   lies to the pixel's own, so that a body's occlusion does not bleed onto the one behind it. A
   pixel's normal is rebuilt from the depth of its neighbours, taking on each axis the neighbour
   nearer in depth, so the normal at a body's edge is that of its own face. */
const SceneOcclusion = (() => {
    // Taps per pixel and the turns of the spiral they lie on (SAO's table pairs 12 taps with an
    // odd number of turns, so no two taps line up).
    const TAPS = 12, TURNS = 7;
    // The occlusion's reach in the world, as a share of the camera's distance from the point it
    // turns about: 5 % of it, 50 m with the camera 1 km away. A fixed reach in metres would darken
    // a licence-wide view into a smudge and miss the folds of a body seen close; a share keeps the
    // same share of the picture. It is wide enough that the occlusion follows a body's folds and
    // not each step of its contouring on the model's cells (the stair BIAS ignores).
    const REACH_SHARE = 0.05;
    // No tap is taken farther than this many pixels from its pixel: a reach drawn wider than that
    // (a body seen very close) reads texels far apart, which is slow, for no change in the picture.
    const MAX_REACH_PX = 96;
    // SAO's estimator: a tap occludes by how far it stands above the pixel's face, less BIAS (as
    // a share of the reach), so neither the rounding of a flat face's depth nor the shallow steps
    // of a contoured surface darken it; EPSILON keeps a tap on the pixel's own point from dividing
    // by nought, and STRENGTH scales the sum. The occlusion is then mixed into the solids' light
    // at SHARE, so the deepest fold keeps 1 - SHARE of its light and a body's colour stays
    // readable in it. Under the solids' matte light it is 0.35, half the share the view's first
    // light took, for the owner to confirm (BACKLOG.md, the 3-D view's light).
    const BIAS = 0.12, EPSILON = 0.01, STRENGTH = 1.6, SHARE = 0.35;
    // The blur and the upsampling weigh a neighbour by how near its depth lies to the pixel's own:
    // nought once the two differ by 1 / DEPTH_SHARPNESS of their distance from the eye (4 %).
    const DEPTH_SHARPNESS = 25;
    const number = SceneShading.number;
    const HEADER = `#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
uniform vec2 clip;uniform vec4 lens;uniform float span;
float viewZ(float d){return 2.*clip.x*clip.y/(clip.y+clip.x-(2.*d-1.)*(clip.y-clip.x));}
vec3 viewAt(vec2 t,float d){vec2 c=t*2.-1.;float z=viewZ(d);return vec3((c.x+lens.z)*z*lens.x,(c.y+lens.w)*z*lens.y,-z);}
vec2 packKey(float k){k=clamp(k,0.,1.);float h=floor(k*256.);return vec2(h/256.,k*256.-h);}
float unpackKey(vec2 p){return p.x*(256./257.)+p.y*(1./257.);}
float keyOf(float z){return log(max(z,clip.x)/clip.x)/span;}
float near(float a,float b){return max(0.,1.-abs(a-b)*span*${number(DEPTH_SHARPNESS)});}
`;
    // The occlusion at half resolution, from the solids' depth at half resolution (``low``
    // pixels), its taps ``r`` pixels of the full frame away: (occlusion, depth key in two bytes,
    // 1 on a solid).
    const OCCLUSION = `${HEADER}uniform sampler2D depth;uniform vec2 full;uniform vec2 low;uniform float reach;uniform float scale;
void main(){vec2 uv=gl_FragCoord.xy/low;float d=texture2D(depth,uv).r;if(d>=1.){gl_FragColor=vec4(1.,0.,0.,0.);return;}
 vec3 c=viewAt(uv,d);vec2 px=1./low;
 float dl=texture2D(depth,uv-vec2(px.x,0.)).r,dr=texture2D(depth,uv+vec2(px.x,0.)).r,dd=texture2D(depth,uv-vec2(0.,px.y)).r,du=texture2D(depth,uv+vec2(0.,px.y)).r;
 vec3 ex=abs(dl-d)<abs(dr-d)?c-viewAt(uv-vec2(px.x,0.),dl):viewAt(uv+vec2(px.x,0.),dr)-c;
 vec3 ey=abs(dd-d)<abs(du-d)?c-viewAt(uv-vec2(0.,px.y),dd):viewAt(uv+vec2(0.,px.y),du)-c;
 vec3 n=normalize(cross(ex,ey));if(dot(n,c)>0.)n=-n;
 float z=-c.z,r=min(scale*reach/z,${number(MAX_REACH_PX)}),sum=0.;
 if(r>=2.){float turn=6.2831853*fract(52.9829189*fract(dot(gl_FragCoord.xy,vec2(0.06711056,0.00583715))));
  for(int i=0;i<${TAPS};i++){float a=(float(i)+.5)/${TAPS}.,angle=a*${number(TURNS * 2 * Math.PI)}+turn;
   vec2 t=uv+a*r*vec2(cos(angle),sin(angle))/full;if(t.x<0.||t.y<0.||t.x>1.||t.y>1.)continue;
   float dq=texture2D(depth,t).r;if(dq>=1.)continue;
   vec3 v=(viewAt(t,dq)-c)/reach;float vv=dot(v,v),f=max(1.-vv,0.);
   sum+=f*f*f*max((dot(v,n)-${number(BIAS)})/(${number(EPSILON)}+vv),0.);}}
 gl_FragColor=vec4(max(0.,1.-${number(STRENGTH * 5 / TAPS)}*sum),packKey(keyOf(z)),1.);}`;
    // The separable blur on one surface (along ``axis``), SAO's Gaussian of nine taps.
    const BLUR = `${HEADER}uniform sampler2D source;uniform vec2 axis;uniform vec2 size;
void main(){vec2 uv=gl_FragCoord.xy/size;vec4 c=texture2D(source,uv);if(c.a<.5){gl_FragColor=c;return;}
 float key=unpackKey(c.gb),sum=c.r*.153170,total=.153170;
 for(int k=-4;k<=4;k++){if(k==0)continue;vec4 s=texture2D(source,uv+axis*float(k)/size);if(s.a<.5)continue;
  float w=(k==1||k==-1?.144893:k==2||k==-2?.122649:k==3||k==-3?.092902:.062970)*near(unpackKey(s.gb),key);sum+=s.r*w;total+=w;}
 gl_FragColor=vec4(sum/total,c.gba);}`;
    // A pixel's occlusion brought up from the half-resolution ``occlusion`` (``low`` pixels): the
    // four nearest values, each weighed by how near its depth key lies to the pixel's ``key``
    // (over the depth ``span`` of the frame), which the solids read (scene_three). ``tile`` places
    // the pixel in the frame the occlusion was worked out for: a tile of a picture drawn ``1 /
    // tile.z`` times the frame's size starts ``tile.xy`` pixels of that picture from its corner
    // (the snapshot's tiles, SceneThree's tileRow), so each tile reads its own part of the whole
    // frame's occlusion and none is darkened differently at its edges; (0, 0, 1) on the screen.
    const UPSAMPLE = `float occlusionAt(sampler2D occlusion,vec2 low,float key,float span,vec3 tile){vec2 h=(gl_FragCoord.xy+tile.xy)*tile.z*.5-.5,i=floor(h),f=h-i;float sum=0.,total=0.;
 for(int k=0;k<4;k++){vec2 o=vec2(mod(float(k),2.),floor(float(k)/2.));vec4 s=texture2D(occlusion,(i+o+.5)/low);
  float w=(o.x>.5?f.x:1.-f.x)*(o.y>.5?f.y:1.-f.y)*(s.a<.5?0.:max(max(0.,1.-abs(s.g*(256./257.)+s.b*(1./257.)-key)*span*${number(DEPTH_SHARPNESS)}),.001));sum+=s.r*w;total+=w;}
 return total>0.?sum/total:1.;}
`;
    return { OCCLUSION, BLUR, UPSAMPLE, SHARE, REACH_SHARE };
})();
