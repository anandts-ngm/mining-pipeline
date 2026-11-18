// scene_shading.js is generated from scene_shading.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* How the page lights the meshes it shades: the bodies, their shells and the geological surfaces.
   Draped images, sections, sample markers and drill symbols are drawn unlit in their own colours,
   so they equal their legends; none of this touches them. Everything here is presentation: it
   changes how a surface looks, never where it is or what value it carries. */
const SceneShading = (() => {
    // Three lights, as a body is lit on a cloudy day with the sun behind the reader: a key light
    // from the viewer's upper right (it turns with the camera, so the side the reader looks at is
    // always lit), and a sky above and the ground below (a hemisphere light), so a face turned up
    // reads lighter than one turned down from any side. Sky and ground are neutral grey: a tinted
    // sky would shift every legend colour's hue on the faces it lights.
    const KEY = 1.0, SKY = 0.35, GROUND = 0.08;
    // A face square to the key light gets the key's full strength and the sky's share by how far
    // it faces up, which turns with the camera: 0.65 in a level view, 0.93 in a plan view and at
    // most 0.96 looking steeply down. The exposure makes such a face exactly as bright as its
    // colour where that share is 0.8, between them, so a face lit head-on shows its legend colour
    // in any view from level to plan.
    const REFERENCE_SKY_SHARE = 0.8;
    const EXPOSURE = 1 / (KEY + GROUND + (SKY - GROUND) * REFERENCE_SKY_SHARE);
    // The light adds in linear colour and is converted to sRGB once, at the end. Above SHOULDER a
    // colour rolls off smoothly toward white instead of clipping: the shoulder of the Khronos PBR
    // Neutral tone mapper (Khronos Group 2024, github.com/KhronosGroup/ToneMapping), its rational
    // compression and its desaturation of 0.15. Its toe is left out, since it offsets the 4 %
    // specular reflection physically based materials add, which these do not, and the shoulder
    // starts at 0.9 instead of 0.76, so the brightest legend colours are hardly compressed. An
    // S-shaped film curve cannot keep the legends: the ACES fits of Narkowicz (2015) and Hill
    // leave the shell colours up to 9.4 and 10.5 CIEDE2000 from their swatches at their best
    // exposure. Lit head-on, every shell, certainty and coincidence colour is drawn within 1.4
    // CIEDE2000 of its swatch and a categorical one within 1.7, 0.7 on average, from level to
    // plan view (tests/test_scene_lighting.py).
    const SHOULDER = 0.9, DESATURATION = 0.15;
    // A body's faint highlight, light from the key reflected back at the viewer (Blinn-Phong).
    // The exponent keeps it a small spot near where a face turns halfway between the key and the
    // viewer, adding 0.002 to a face lit head-on, so that face keeps its legend colour.
    const BODY_GLOSS = 0.15, HIGHLIGHT_POWER = 128;
    const number = (value: number) => value.toFixed(6);
    // ``shaded`` takes an sRGB colour, a unit normal turned toward the viewer and the world's up,
    // both in view space, and returns the sRGB colour drawn.
    const GLSL = `const vec3 KEY_LIGHT=vec3(${[0.4, 0.3, 0.85].map(v => number(v / Math.hypot(0.4, 0.3, 0.85))).join(',')});
vec3 toLinear(vec3 c){return mix(c/12.92,pow((c+0.055)/1.055,vec3(2.4)),step(vec3(0.04045),c));}
vec3 toSrgb(vec3 c){c=clamp(c,0.,1.);return mix(c*12.92,1.055*pow(c,vec3(1./2.4))-0.055,step(vec3(0.0031308),c));}
vec3 shoulder(vec3 c){float peak=max(c.r,max(c.g,c.b));if(peak<=${number(SHOULDER)})return c;float d=${number(1 - SHOULDER)};float top=1.-d*d/(peak+d-${number(SHOULDER)});c*=top/peak;return mix(c,vec3(top),1.-1./(${number(DESATURATION)}*(peak-top)+1.));}
vec3 shaded(vec3 colour,vec3 n,vec3 up,float gloss){float key=max(dot(n,KEY_LIGHT),0.),sky=0.5+0.5*dot(n,up);
 vec3 light=toLinear(colour)*(${number(KEY)}*key+mix(${number(GROUND)},${number(SKY)},sky))*${number(EXPOSURE)};
 if(gloss>0.)light+=gloss*pow(max(dot(n,normalize(KEY_LIGHT+vec3(0.,0.,1.))),0.),${number(HIGHLIGHT_POWER)});
 return toSrgb(shoulder(light));}`;
    return {GLSL, BODY_GLOSS};
})();
