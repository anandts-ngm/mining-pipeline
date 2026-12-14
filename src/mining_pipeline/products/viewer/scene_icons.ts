// scene_icons.js is generated from scene_icons.ts by `npm run build`: edit the TypeScript, never the JavaScript.
"use strict";
/* The icons of the page's controls: each a filled path on a grid of 16 by 16 pixels, drawn in the
   colour of the text around it, so the page fetches nothing.

   All but five are Blueprint's icons. Their path data is copied unchanged from the npm package
   @blueprintjs/icons 6.17.0 (src/generated/16px/paths/<name>.ts), Copyright Palantir
   Technologies, Inc., licensed under the Apache License, Version 2.0; the licence is
   viewer/LICENSE-blueprint.txt and the notice of what the view takes from Blueprint is
   viewer/NOTICE-blueprint.txt, and every page carries both in a comment in its head. Blueprint
   has no icon for a section through a volume, for a model's cells at a cutoff, a surface
   between cell centres, a ruler or a drill hole, so the slice, volume, surface, measure and hole
   icons are drawn here on the same grid in the same manner: lines 2 pixels wide, corners
   rounded by 1 pixel, the path filled even-odd as Blueprint fills its own.

   A control names its icon with a <scene-icon name="..."> element. This script is one of the few
   that run at the top of the page, before its data, so the element is defined before the parser
   reaches the toolbar and each icon is drawn as soon as it is read, while the data still loads.
   The style draws some icons of its own as backgrounds (a group's disclosure caret, the current
   licence's tick, a list's arrows and a ticked or partly ticked checkbox's mark); they are set here as custom
   properties of the document, --icon-<name>, each a picture of the icon in the colour of another
   custom property, since a background image cannot take its colour from the text. */
const SceneIcons = (() => {
    const SVG = "http://www.w3.org/2000/svg";
    // Blueprint's 16-pixel icons, by Blueprint's names.
    const BLUEPRINT: Record<string, string> = {
        "book": "M2 1v14c0 .55.45 1 1 1h1V0H3c-.55 0-1 .45-1 1m11-1h-1v7l-2-2-2 2V0H5v16h8c.55 0 1-.45 1-1V1c0-.55-.45-1-1-1",
        "camera": "M15 3h-2.59L10.7 1.29A.96.96 0 0 0 10 1H6c-.28 0-.53.11-.71.29L3.59 3H1c-.55 0-1 .45-1 1v7c0 .55.45 1 1 1h2.56c1.1 1.22 2.67 2 4.44 2s3.34-.78 4.44-2H15c.55 0 1-.45 1-1V4c0-.55-.45-1-1-1M3 6H1V5h2zm5 6c-2.21 0-4-1.79-4-4s1.79-4 4-4 4 1.79 4 4-1.79 4-4 4m0-6c-1.1 0-2 .9-2 2s.9 2 2 2 2-.9 2-2-.9-2-2-2",
        "caret-up": "M11.87 9.17s.01 0 0 0l-3.5-4C8.28 5.07 8.15 5 8 5s-.28.07-.37.17l-3.5 4a.495.495 0 0 0 .37.83h7a.495.495 0 0 0 .37-.83",
        "caret-down": "M12 6.5c0-.28-.22-.5-.5-.5h-7a.495.495 0 0 0-.37.83l3.5 4c.09.1.22.17.37.17s.28-.07.37-.17l3.5-4c.08-.09.13-.2.13-.33",
        "caret-right": "M11 8c0-.15-.07-.28-.17-.37l-4-3.5A.495.495 0 0 0 6 4.5v7a.495.495 0 0 0 .83.37l4-3.5c.1-.09.17-.22.17-.37",
        "cube": "M14.194 3.54 8 7.41 1.806 3.54 7.504.283a1 1 0 0 1 .992 0zm.75.71a1 1 0 0 1 .056.33v6.84a1 1 0 0 1-.504.868L8.5 15.714V8.277zm-13.888 0L7.5 8.277v7.437l-5.996-3.426A1 1 0 0 1 1 11.42V4.58a1 1 0 0 1 .056-.33",
        "duplicate": "M15 0H5c-.55 0-1 .45-1 1v2h2V2h8v7h-1v2h2c.55 0 1-.45 1-1V1c0-.55-.45-1-1-1m-4 4H1c-.55 0-1 .45-1 1v10c0 .55.45 1 1 1h10c.55 0 1-.45 1-1V5c0-.55-.45-1-1-1m-1 10H2V6h8z",
        "document": "M9 0H3c-.55 0-1 .45-1 1v14c0 .55.45 1 1 1h10c.55 0 1-.45 1-1V5zm3 14H4V2h4v4h4z",
        "double-caret-vertical": "M5 7h6a1.003 1.003 0 0 0 .71-1.71l-3-3C8.53 2.11 8.28 2 8 2s-.53.11-.71.29l-3 3A1.003 1.003 0 0 0 5 7m6 2H5a1.003 1.003 0 0 0-.71 1.71l3 3c.18.18.43.29.71.29s.53-.11.71-.29l3-3A1.003 1.003 0 0 0 11 9",
        "eye-open": "M8.002 7.003a1.003 1.003 0 0 0 0 2.005 1.003 1.003 0 0 0 0-2.005m7.988.972v-.07a.7.7 0 0 0-.17-.36c-.509-.673-1.118-1.264-1.737-1.806-1.328-1.173-2.846-2.155-4.523-2.546a6.7 6.7 0 0 0-2.925-.06c-.889.18-1.738.541-2.546.992C2.84 4.837 1.692 5.81.694 6.902c-.18.211-.36.411-.53.632a.74.74 0 0 0 0 .932c.51.672 1.119 1.264 1.738 1.805 1.328 1.173 2.846 2.156 4.523 2.547.968.23 1.947.24 2.925.04.889-.18 1.738-.542 2.546-.993 1.248-.712 2.397-1.684 3.395-2.777.18-.2.37-.411.54-.632.09-.1.149-.23.169-.36v-.1c0-.01-.01-.01-.01-.02m-7.988 3.038a3 3 0 0 1-2.995-3.008 3 3 0 0 1 2.995-3.008 3 3 0 0 1 2.996 3.008 3 3 0 0 1-2.996 3.008",
        "home": "M2 10v5c0 .55.45 1 1 1h3v-5h4v5h3c.55 0 1-.45 1-1v-5L8 4zm13.71-2.71L14 5.59V2c0-.55-.45-1-1-1s-1 .45-1 1v1.59L8.71.29C8.53.11 8.28 0 8 0s-.53.11-.71.29l-7 7a1.003 1.003 0 0 0 1.42 1.42L8 2.41l6.29 6.29c.18.19.43.3.71.3a1.003 1.003 0 0 0 .71-1.71",
        "info-sign": "M8 0C3.58 0 0 3.58 0 8s3.58 8 8 8 8-3.58 8-8-3.58-8-8-8M7 3h2v2H7zm3 10H6v-1h1V7H6V6h3v6h1z",
        "key-command": "M12 9h-1V7h1c1.66 0 3-1.34 3-3s-1.34-3-3-3-3 1.34-3 3v1H7V4c0-1.66-1.34-3-3-3S1 2.34 1 4s1.34 3 3 3h1v2H4c-1.66 0-3 1.34-3 3s1.34 3 3 3 3-1.34 3-3v-1h2v1c0 1.66 1.34 3 3 3s3-1.34 3-3-1.34-3-3-3m0-6c.55 0 1 .45 1 1s-.45 1-1 1-1-.45-1-1 .45-1 1-1M4 13c-.55 0-1-.45-1-1s.45-1 1-1 1 .45 1 1-.45 1-1 1m0-8c-.55 0-1-.45-1-1s.45-1 1-1 1 .45 1 1-.45 1-1 1m5 4H7V7h2zm3 4c-.55 0-1-.45-1-1s.45-1 1-1 1 .45 1 1-.45 1-1 1",
        "layers": "m.55 4.89 7 3c.14.07.29.11.45.11s.31-.04.45-.11l7-3a.998.998 0 0 0-.06-1.81L8.4.08a1 1 0 0 0-.79 0l-6.99 3a.992.992 0 0 0-.07 1.81M15 11c-.16 0-.31.04-.45.11L8 14l-6.55-2.9c-.14-.06-.29-.1-.45-.1-.55 0-1 .45-1 1 0 .39.23.73.55.89l7 3c.14.07.29.11.45.11s.31-.04.45-.11l7-3c.32-.16.55-.5.55-.89 0-.55-.45-1-1-1m0-4c-.16 0-.31.04-.45.11L8 10 1.45 7.11A1 1 0 0 0 1 7c-.55 0-1 .45-1 1 0 .39.23.73.55.89l7 3c.14.07.29.11.45.11s.31-.04.45-.11l7-3c.32-.16.55-.5.55-.89 0-.55-.45-1-1-1",
        "link": "M4.99 11.99c.28 0 .53-.11.71-.29l6-6a1.003 1.003 0 0 0-1.42-1.42l-6 6a1.003 1.003 0 0 0 .71 1.71m3.85-2.02L6.4 12.41l-1 1-.01-.01c-.36.36-.85.6-1.4.6-1.1 0-2-.9-2-2 0-.55.24-1.04.6-1.4l-.01-.01 1-1 2.44-2.44c-.33-.1-.67-.16-1.03-.16-1.1 0-2.09.46-2.81 1.19l-.02-.02-1 1 .02.02c-.73.72-1.19 1.71-1.19 2.81 0 2.21 1.79 4 4 4 1.1 0 2.09-.46 2.81-1.19l.02.02 1-1-.02-.02c.73-.72 1.19-1.71 1.19-2.81 0-.35-.06-.69-.15-1.02m7.15-5.98c0-2.21-1.79-4-4-4-1.1 0-2.09.46-2.81 1.19l-.02-.02-1 1 .02.02c-.72.72-1.19 1.71-1.19 2.81 0 .36.06.69.15 1.02l2.44-2.44 1-1 .01.01c.36-.36.85-.6 1.4-.6 1.1 0 2 .9 2 2 0 .55-.24 1.04-.6 1.4l.01.01-1 1-2.43 2.45c.33.09.67.15 1.02.15 1.1 0 2.09-.46 2.81-1.19l.02.02 1-1-.02-.02a3.92 3.92 0 0 0 1.19-2.81",
        "map": "m15.55 3.17-4.49-3A.98.98 0 0 0 9.99.15L5.53 2.82 1.56.17A1.003 1.003 0 0 0 0 1v11c0 .35.18.65.45.83l4.49 3a.98.98 0 0 0 1.07.02l4.46-2.67 3.97 2.65A1.003 1.003 0 0 0 16 15V4c0-.35-.18-.65-.45-.83M5 13.46l-3-2v-8.6l2.94 1.96c.02.02.04.03.06.04zm5-2.32s-.01 0-.01.01L6 13.53V4.86s.01 0 .01-.01L10 2.47zm4 1.99-2.94-1.96c-.02-.01-.04-.02-.05-.03v-8.6l3 2v8.59z",
        "numbered-list": "M2.76 7h1.26V0h-.94c-.04.21-.12.39-.25.54q-.195.225-.48.36c-.18.09-.39.16-.62.2s-.46.06-.71.06v.9h1.74zm-.59 7.17c.18-.12.37-.25.58-.37a11 11 0 0 0 1.24-.83c.2-.16.37-.33.52-.51.15-.19.28-.39.37-.61s.14-.47.14-.74c0-.22-.04-.45-.12-.7-.08-.26-.21-.49-.4-.69-.18-.21-.43-.39-.72-.52-.3-.14-.68-.21-1.12-.21-.41 0-.77.07-1.08.2-.32.14-.58.32-.8.56-.22.23-.38.51-.49.84-.11.32-.16.67-.16 1.05h1.19c.01-.24.03-.47.08-.67.05-.21.11-.39.21-.54.09-.15.22-.27.38-.36s.35-.13.59-.13q.39 0 .63.12c.16.08.29.18.38.3q.135.18.18.39c.03.14.05.27.05.4-.01.27-.08.5-.22.71s-.32.4-.53.57c-.22.18-.45.34-.71.49s-.51.31-.74.47q-.75.465-1.17 1.11c-.3.41-.44.91-.45 1.48h5v-1H1.43c.05-.15.14-.29.27-.43.14-.13.29-.26.47-.38M15.01 1.99h-7c-.55 0-1 .45-1 1v1c0 .55.45 1 1 1h7c.55 0 1-.45 1-1v-1c0-.55-.44-1-1-1m0 9h-7c-.55 0-1 .45-1 1v1c0 .55.45 1 1 1h7c.55 0 1-.45 1-1v-1c0-.55-.44-1-1-1",
        "panel-stats": "M15 1c.6 0 1 .4 1 1v11c0 .6-.4 1-1 1H1c-.6 0-1-.4-1-1V2c0-.6.4-1 1-1zM2 3v9h6V3zm7 0v9h5V3zm4 8h-3v-1h3zm0-2h-3V8h3zm0-2h-3V6h3zm0-2h-3V4h3z",
        "path-search": "m15 14.62-4-2.4V9.77c-.32.09-.66.15-1 .18v2.27l-4 2.4V8.71c-.38-.31-.72-.66-1-1.06v6.97l-4-2.4V8c.55 0 1-.45 1-1s-.45-1-1-1V1.38l3.15 1.89c.08-.34.18-.66.32-.97L.76.07v.01A.5.5 0 0 0 .5 0C.22 0 0 .22 0 .5v12c0 .18.1.33.25.42v.01l5 3v-.01c.07.05.16.08.25.08s.18-.03.25-.08v.01l4.74-2.85 4.74 2.85v-.01c.09.05.18.08.27.08.28 0 .5-.22.5-.5v-3.78c-.3.17-.63.28-1 .28zM2 5c0 .55.45 1 1 1s1-.45 1-1-.45-1-1-1-1 .45-1 1m6-1c-.55 0-1 .45-1 1s.45 1 1 1 1-.45 1-1-.45-1-1-1m7.75-.92-1.19-.72c.18.43.29.9.36 1.38l.08.04v3.39l1 1V3.5c0-.18-.1-.33-.25-.42M10 2c-.55 0-1 .45-1 1s.45 1 1 1 1-.45 1-1-.45-1-1-1m3.3 4.89c.44-.7.7-1.51.7-2.39C14 2.01 11.99 0 9.5 0S5 2.01 5 4.5 7.01 9 9.5 9c.88 0 1.69-.26 2.39-.7l2.41 2.41c.17.18.42.29.7.29a1.003 1.003 0 0 0 .71-1.71zM9.5 8C7.57 8 6 6.43 6 4.5S7.57 1 9.5 1 13 2.57 13 4.5 11.43 8 9.5 8",
        "properties": "M2 6C.9 6 0 6.9 0 8s.9 2 2 2 2-.9 2-2-.9-2-2-2m4-3h9c.55 0 1-.45 1-1s-.45-1-1-1H6c-.55 0-1 .45-1 1s.45 1 1 1m-4 9c-1.1 0-2 .9-2 2s.9 2 2 2 2-.9 2-2-.9-2-2-2m13-5H6c-.55 0-1 .45-1 1s.45 1 1 1h9c.55 0 1-.45 1-1s-.45-1-1-1m0 6H6c-.55 0-1 .45-1 1s.45 1 1 1h9c.55 0 1-.45 1-1s-.45-1-1-1M2 0C.9 0 0 .9 0 2s.9 2 2 2 2-.9 2-2-.9-2-2-2",
        "search": "m15.55 13.43-2.67-2.68a6.94 6.94 0 0 0 1.11-3.76c0-3.87-3.13-7-7-7s-7 3.13-7 7 3.13 7 7 7c1.39 0 2.68-.42 3.76-1.11l2.68 2.67a1.498 1.498 0 1 0 2.12-2.12m-8.56-1.44c-2.76 0-5-2.24-5-5s2.24-5 5-5 5 2.24 5 5-2.24 5-5 5",
        "small-cross": "m9.41 8 2.29-2.29c.19-.18.3-.43.3-.71a1.003 1.003 0 0 0-1.71-.71L8 6.59l-2.29-2.3a1.003 1.003 0 0 0-1.42 1.42L6.59 8 4.3 10.29c-.19.18-.3.43-.3.71a1.003 1.003 0 0 0 1.71.71L8 9.41l2.29 2.29c.18.19.43.3.71.3a1.003 1.003 0 0 0 .71-1.71z",
        "small-minus": "M11 7H5c-.55 0-1 .45-1 1s.45 1 1 1h6c.55 0 1-.45 1-1s-.45-1-1-1",
        "small-tick": "M12 5c-.28 0-.53.11-.71.29L7 9.59l-2.29-2.3a1.003 1.003 0 0 0-1.42 1.42l3 3c.18.18.43.29.71.29s.53-.11.71-.29l5-5A1.003 1.003 0 0 0 12 5",
        "tick-circle": "M8 16c-4.42 0-8-3.58-8-8s3.58-8 8-8 8 3.58 8 8-3.58 8-8 8m4-11c-.28 0-.53.11-.71.29L7 9.59l-2.29-2.3a1.003 1.003 0 0 0-1.42 1.42l3 3c.18.18.43.29.71.29s.53-.11.71-.29l5-5A1.003 1.003 0 0 0 12 5",
        "tint": "M7.88 1s-4.9 6.28-4.9 8.9c.01 2.82 2.34 5.1 4.99 5.1 2.65-.01 5.03-2.3 5.03-5.13C12.99 7.17 7.88 1 7.88 1",
        "zoom-to-fit": "M11 10a1.003 1.003 0 0 0 1.71.71l2-2c.18-.18.29-.43.29-.71s-.11-.53-.29-.71l-2-2a1.003 1.003 0 0 0-1.42 1.42L12.59 8 11.3 9.29c-.19.18-.3.43-.3.71M1 5c.55 0 1-.45 1-1V2h2c.55 0 1-.45 1-1s-.45-1-1-1H1C.45 0 0 .45 0 1v3c0 .55.45 1 1 1m4 1a1.003 1.003 0 0 0-1.71-.71l-2 2C1.11 7.47 1 7.72 1 8s.11.53.29.71l2 2a1.003 1.003 0 0 0 1.42-1.42L3.41 8 4.7 6.71c.19-.18.3-.43.3-.71m1-1c.28 0 .53-.11.71-.29L8 3.41 9.29 4.7c.18.19.43.3.71.3a1.003 1.003 0 0 0 .71-1.71l-2-2C8.53 1.11 8.28 1 8 1s-.53.11-.71.29l-2 2A1.003 1.003 0 0 0 6 5m9 6c-.55 0-1 .45-1 1v2h-2c-.55 0-1 .45-1 1s.45 1 1 1h3c.55 0 1-.45 1-1v-3c0-.55-.45-1-1-1m0-11h-3c-.55 0-1 .45-1 1s.45 1 1 1h2v2c0 .55.45 1 1 1s1-.45 1-1V1c0-.55-.45-1-1-1M4 14H2v-2c0-.55-.45-1-1-1s-1 .45-1 1v3c0 .55.45 1 1 1h3c.55 0 1-.45 1-1s-.45-1-1-1m6-3c-.28 0-.53.11-.71.29L8 12.59 6.71 11.3A.97.97 0 0 0 6 11a1.003 1.003 0 0 0-.71 1.71l2 2c.18.18.43.29.71.29s.53-.11.71-.29l2-2A1.003 1.003 0 0 0 10 11",
    };
    // The view's own icons, drawn on Blueprint's grid.
    const DRAWN: Record<string, string> = {
        // A box cut through by a plane that stands out of it above and below: the vertical
        // section or the horizontal cut of the Slice tool.
        "slice": "M6 2H1a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h5v-2H2V4h4zm1-2h2v16H7zm3 2h5a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1h-5v-2h4V4h-4z",
        // Four cells, three filled and one left open, for the Volume tool: a model's cells at or
        // above a cutoff drawn, the rest not.
        "volume": "M2 1h4a1 1 0 0 1 1 1v4a1 1 0 0 1-1 1H2a1 1 0 0 1-1-1V2a1 1 0 0 1 1-1zm8 0h4a1 1 0 0 1 1 1v4a1 1 0 0 1-1 1h-4a1 1 0 0 1-1-1V2a1 1 0 0 1 1-1zM2 9h4a1 1 0 0 1 1 1v4a1 1 0 0 1-1 1H2a1 1 0 0 1-1-1v-4a1 1 0 0 1 1-1zm8 0h4a1 1 0 0 1 1 1v4a1 1 0 0 1-1 1h-4a1 1 0 0 1-1-1v-4a1 1 0 0 1 1-1zm1 2v2h2v-2z",
        // A diamond of two flat facets, for a body drawn as the surface between its model's cell
        // centres, in the legend's key of marks beside the Volume tool's cells for its blocks.
        "surface": "M8 .5 15.5 8 8 15.5 .5 8zM7 4.34V11.66L3.34 8zM9 4.34 12.66 8 9 11.66z",
        // A ruler with a long tick in the middle and a short one either side, for the Measure tool.
        "measure": "M1 4h14a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1H1a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1zm1 2v4h12V6h-2v2h-1V6H9v3H7V6H5v2H4V6z",
        // The ground, and a hole running down from it at about the rig's 60 degrees, for the hole
        // sketch.
        "hole": "M1 2h14a1 1 0 0 1 0 2H1a1 1 0 0 1 0-2zm4.36 2.69 5.4 9a1 1 0 0 1-1.72 1.02l-5.4-9a1 1 0 0 1 1.72-1.02z",
    };
    const PATHS: Record<string, string> = {...BLUEPRINT, ...DRAWN};

    function pathOf(name: string) {
        const path = PATHS[name];
        if (path === undefined) throw new Error(`no icon is named ${name}`);
        return path;
    }

    /** The icon ``name`` as an SVG element, filled in the current colour. */
    function draw(name: string): SVGSVGElement {
        const svg = document.createElementNS(SVG, "svg"), path = document.createElementNS(SVG, "path");
        svg.setAttribute("viewBox", "0 0 16 16");
        svg.setAttribute("aria-hidden", "true");
        svg.setAttribute("focusable", "false");
        path.setAttribute("d", pathOf(name));
        path.setAttribute("fill-rule", "evenodd");
        svg.append(path);
        return svg;
    }

    /** The icon ``name`` drawn in ``colour``, as a CSS image. */
    function image(name: string, colour: string) {
        const svg = `<svg xmlns="${SVG}" viewBox="0 0 16 16"><path fill="${colour}" fill-rule="evenodd" d="${pathOf(name)}"/></svg>`;
        return `url("data:image/svg+xml,${encodeURIComponent(svg)}")`;
    }

    // The icons the style draws as backgrounds: the custom property each is set as, the icon and
    // the custom property it takes its colour from. A ticked checkbox draws the tick, and a
    // group's tick with only some of its layers on the minus, in the pressed control's text
    // colour; the current licence's tick the link colour.
    const STYLED: [string, string, string][] = [
        ["--icon-caret-right", "caret-right", "--icon"], ["--icon-small-tick", "small-tick", "--accent"],
        ["--icon-double-caret-vertical", "double-caret-vertical", "--icon"], ["--icon-tick-pressed", "small-tick", "--pressed-text"],
        ["--icon-minus-pressed", "small-minus", "--pressed-text"],
    ];
    if (typeof document !== "undefined") {
        const root = document.documentElement, style = getComputedStyle(root);
        for (const [property, name, colour] of STYLED) root.style.setProperty(property, image(name, style.getPropertyValue(colour).trim()));
    }
    if (typeof customElements !== "undefined" && !customElements.get("scene-icon")) {
        customElements.define("scene-icon", class extends HTMLElement {
            connectedCallback() {
                if (this.firstChild) return;
                this.setAttribute("aria-hidden", "true");
                this.append(draw(this.getAttribute("name") || ""));
            }
        });
    }
    return {names: Object.keys(PATHS), blueprint: Object.keys(BLUEPRINT), drawn: Object.keys(DRAWN), path: pathOf, draw, image};
})();
